import type {
  AnalysisRecord,
  EventDetailPayload,
  QuickFlipConfigUpdatePayload,
  QuickFlipConfigUpdateResult,
  LiveTradeDecisionFeedPayload,
  LiveTradePayload,
  MarketDetailPayload,
  OverviewPayload,
  AllDataResetPayload,
  PaperTradingResetPayload,
  PortfolioPayload,
  QuickFlipPayload,
  MarketRow,
  SafetyPayload
} from "./types";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_DASHBOARD_API_URL || "http://127.0.0.1:4000";

const MAX_ERROR_BODY_LENGTH = 500;
const GLOBAL_API_REVALIDATE_SECONDS = Number.parseInt(
  process.env.NEXT_PUBLIC_DASHBOARD_API_REVALIDATE_SECONDS || "8",
  10
);
const DEFAULT_REVALIDATE_SECONDS = Number.isFinite(GLOBAL_API_REVALIDATE_SECONDS)
  ? Math.max(0, GLOBAL_API_REVALIDATE_SECONDS)
  : 8;
const MAX_REVALIDATE_SECONDS = 60;

type RequestApiOptions = RequestInit & {
  next?: {
    revalidate?: number;
  };
};

const REVALIDATE_PATH_OVERRIDES: Array<{ prefix: string; seconds: number }> = [
  { prefix: "/api/live-trade/decisions", seconds: 5 },
  { prefix: "/api/live-trade", seconds: 5 },
  { prefix: "/api/dashboard/overview", seconds: 5 },
  { prefix: "/api/portfolio", seconds: 10 },
  { prefix: "/api/safety", seconds: 10 },
  { prefix: "/api/quick-flip", seconds: 10 },
  { prefix: "/api/analysis/requests", seconds: 8 },
  { prefix: "/api/markets", seconds: 12 },
  { prefix: "/api/events", seconds: 12 }
];

function getObjectStringField(value: unknown, field: string): string {
  if (typeof value !== "object" || value === null || !(field in value)) {
    return "";
  }

  const fieldValue = (value as Record<string, unknown>)[field];
  return typeof fieldValue === "string" ? fieldValue : "";
}

export function isNextDynamicServerUsageError(error: unknown): boolean {
  const digest = getObjectStringField(error, "digest");
  const description = getObjectStringField(error, "description");
  const message = error instanceof Error ? error.message : "";

  return (
    digest === "DYNAMIC_SERVER_USAGE" ||
    description.includes("couldn't be rendered statically") ||
    message.includes("Dynamic server usage")
  );
}

function buildDashboardApiErrorMessage({
  path,
  status,
  statusText,
  body
}: {
  path: string;
  status?: number;
  statusText?: string;
  body?: string;
}): string {
  const statusLabel =
    status === undefined
      ? "network error"
      : `${status}${statusText ? ` ${statusText}` : ""}`;
  const bodyLabel = body ? `: ${body}` : "";

  return `API request failed for ${path} (${statusLabel})${bodyLabel}`;
}

async function readErrorBody(response: Response): Promise<string | undefined> {
  try {
    const body = (await response.text()).trim();
    if (!body) {
      return undefined;
    }

    return body.length > MAX_ERROR_BODY_LENGTH
      ? `${body.slice(0, MAX_ERROR_BODY_LENGTH)}...`
      : body;
  } catch {
    return undefined;
  }
}

export class DashboardApiError extends Error {
  readonly path: string;
  readonly url: string;
  readonly status?: number;
  readonly statusText?: string;
  readonly body?: string;
  readonly cause?: unknown;

  constructor(options: {
    path: string;
    url: string;
    status?: number;
    statusText?: string;
    body?: string;
    cause?: unknown;
  }) {
    super(buildDashboardApiErrorMessage(options));
    this.name = "DashboardApiError";
    this.path = options.path;
    this.url = options.url;
    this.status = options.status;
    this.statusText = options.statusText;
    this.body = options.body;
    this.cause = options.cause;
  }
}

function normalizeRevalidateSeconds(path: string): number {
  const normalizedPath = path.replace(/\/+/g, "/");
  const override = REVALIDATE_PATH_OVERRIDES.find((item) =>
    normalizedPath.startsWith(item.prefix)
  );
  const resolved = override
    ? override.seconds
    : Math.min(MAX_REVALIDATE_SECONDS, DEFAULT_REVALIDATE_SECONDS);

  return Number.isFinite(resolved) ? Math.max(0, resolved) : DEFAULT_REVALIDATE_SECONDS;
}

// Paths that back mutation UIs: router.refresh() after a save/reset must see
// the post-mutation payload, so these never go through the Next data cache.
const NO_STORE_PATH_PREFIXES = [
  "/api/quick-flip",
  "/api/stocks",
  "/api/follow",
  "/api/politicians",
  "/api/weather",
  "/api/portfolio",
  "/api/live-trade/decisions"
];

function isNoStorePath(path: string): boolean {
  const normalizedPath = path.replace(/\/+/g, "/");
  return NO_STORE_PATH_PREFIXES.some((prefix) => normalizedPath.startsWith(prefix));
}

function requestDefaultsForGet(path: string): RequestInit & {
  next?: { revalidate?: number };
} {
  // The Next data cache only exists on the server. In the browser,
  // "force-cache" pins the HTTP cache entry forever and freezes polling.
  if (typeof window !== "undefined" || isNoStorePath(path)) {
    return { cache: "no-store" };
  }

  const revalidate = normalizeRevalidateSeconds(path);
  return {
    cache: "force-cache",
    next: { revalidate }
  };
}

async function requestApi<T>(path: string, init?: RequestApiOptions): Promise<T> {
  const url = `${API_BASE_URL}${path}`;
  const method = (init?.method || "GET").toUpperCase();
  const isGet = method === "GET";
  const requestInit: RequestInit & { next?: { revalidate?: number } } = {
    ...(isGet ? requestDefaultsForGet(path) : {}),
    ...init,
    method
  };

  if (isGet && requestInit.cache !== "no-store") {
    if (init?.next?.revalidate !== undefined) {
      requestInit.next = {
        ...(requestInit.next ?? {}),
        revalidate: init.next.revalidate
      };
    }
  }

  let response: Response;

  try {
    response = await fetch(url, requestInit);
  } catch (error) {
    if (isNextDynamicServerUsageError(error)) {
      throw error;
    }

    throw new DashboardApiError({
      path,
      url,
      cause: error
    });
  }

  if (!response.ok) {
    throw new DashboardApiError({
      path,
      url,
      status: response.status,
      statusText: response.statusText,
      body: await readErrorBody(response)
    });
  }

  return (await response.json()) as T;
}

export async function fetchApi<T>(path: string): Promise<T> {
  return requestApi<T>(path);
}

export async function postApi<T>(path: string, body?: unknown): Promise<T> {
  return requestApi<T>(path, {
    method: "POST",
    headers: {
      "content-type": "application/json"
    },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
}

export async function putApi<T>(path: string, body?: unknown): Promise<T> {
  return requestApi<T>(path, {
    method: "PUT",
    headers: {
      "content-type": "application/json"
    },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
}

export function createStreamUrl(topic: string): string {
  return `${API_BASE_URL}/api/stream/${topic}`;
}

export async function getOverview() {
  return fetchApi<OverviewPayload>("/api/dashboard/overview");
}

export interface SafetyQuery {
  arbitrageSide?: "YES" | "NO";
  arbitrageMinNetEdge?: number;
  arbitrageMinMappingConfidence?: number;
  arbitrageSortBy?: "net_edge" | "estimated_edge" | "scanned_at" | "mapping_confidence";
  sourceCategories?: string[];
  sourceStatus?: string;
}

function buildSafetyQueryString(query: SafetyQuery = {}): string {
  const params = new URLSearchParams();
  if (query.arbitrageSide) {
    params.set("arbitrageSide", query.arbitrageSide);
  }
  if (typeof query.arbitrageMinNetEdge === "number" && Number.isFinite(query.arbitrageMinNetEdge)) {
    params.set("arbitrageMinNetEdge", String(query.arbitrageMinNetEdge));
  }
  if (
    typeof query.arbitrageMinMappingConfidence === "number" &&
    Number.isFinite(query.arbitrageMinMappingConfidence)
  ) {
    params.set("arbitrageMinMappingConfidence", String(query.arbitrageMinMappingConfidence));
  }
  if (query.arbitrageSortBy) {
    params.set("arbitrageSortBy", query.arbitrageSortBy);
  }
  if (query.sourceCategories && query.sourceCategories.length > 0) {
    params.set("sourceCategories", query.sourceCategories.join(","));
  }
  if (query.sourceStatus) {
    params.set("sourceStatus", query.sourceStatus);
  }
  const queryString = params.toString();
  return queryString ? `?${queryString}` : "";
}

export async function getSafety(query: SafetyQuery = {}) {
  return fetchApi<SafetyPayload>(`/api/safety${buildSafetyQueryString(query)}`);
}

export async function getMarkets(queryString = "") {
  return fetchApi<{
    items: MarketRow[];
    appliedFilters: {
      search: string;
      ticker: string;
      title: string;
      category: string;
      minVolume: number | null;
      maxVolume: number | null;
      expiryFrom: string;
      expiryTo: string;
      sortBy: "market_id" | "title" | "category" | "volume" | "expiration_ts";
      sortDir: "asc" | "desc";
      limit: number;
    };
  }>(`/api/markets${queryString ? `?${queryString}` : ""}`);
}

export async function getMarketDetail(ticker: string) {
  return fetchApi<MarketDetailPayload>(`/api/markets/${ticker}`);
}

export async function getEventDetail(eventTicker: string) {
  return fetchApi<EventDetailPayload>(`/api/events/${eventTicker}`);
}

export async function getPortfolio() {
  return fetchApi<PortfolioPayload>("/api/portfolio");
}

export async function getQuickFlip() {
  return fetchApi<QuickFlipPayload>("/api/quick-flip");
}

export async function updateQuickFlipConfig(payload: QuickFlipConfigUpdatePayload) {
  return putApi<QuickFlipConfigUpdateResult>("/api/quick-flip/config", payload);
}

export async function clearPaperTradingData() {
  return postApi<PaperTradingResetPayload>("/api/paper-trading/reset", {
    confirmation: "CLEAR PAPER"
  });
}

export async function clearAllData() {
  return postApi<AllDataResetPayload>("/api/dashboard/reset", {
    confirmation: "CLEAR ALL"
  });
}

export async function getAnalysisHistory() {
  return fetchApi<AnalysisRecord[]>("/api/analysis/requests");
}

export async function getLiveTrade(queryString = "") {
  return fetchApi<LiveTradePayload>(`/api/live-trade${queryString ? `?${queryString}` : ""}`);
}

export async function getLiveTradeDecisionFeed(limit?: number) {
  const query = new URLSearchParams();
  if (typeof limit === "number" && Number.isFinite(limit)) {
    query.set("limit", String(limit));
  }

  return fetchApi<LiveTradeDecisionFeedPayload>(
    `/api/live-trade/decisions${query.size ? `?${query.toString()}` : ""}`
  );
}
