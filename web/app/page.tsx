import clsx from "clsx";
import Link from "next/link";
import { ReactNode } from "react";
import { AgentAutoRefresh } from "../components/agent-auto-refresh";
import { AnalysisResultCard } from "../components/analysis-result-card";
import { BarList, CountUp, Donut, RadialGauge, Sparkline, type BarRow, type MixSlice } from "../components/bento";
import { LiveBtcStrip } from "../components/live-btc-strip";
import { LiveScoresStrip } from "../components/live-scores-strip";
import { MarketTable } from "../components/market-table";
import { RuntimeModePanel } from "../components/runtime-mode-panel";
import { Badge, Panel } from "../components/ui";
import {
  describeAgent,
  getFollow,
  getPoliticians,
  getStocks,
  getWeather,
  shortTime,
  signedMoney,
  signedPercent,
  type AgentStatus
} from "../lib/agents";
import { DashboardApiError, getOverview, isNextDynamicServerUsageError } from "../lib/api";
import { formatMoney, formatTimestamp } from "../lib/format";
import type { OverviewPayload } from "../lib/types";

export const dynamic = "force-dynamic";

const EMPTY_OVERVIEW: OverviewPayload = {
  metrics: {
    activePositions: 0,
    realizedPnl: 0,
    todayAiCost: 0,
    totalTrades: 0,
    openExposure: 0
  },
  positions: [],
  trades: [],
  rankedMarkets: [],
  liveBtc: null,
  liveScores: [],
  recentAnalysis: []
};

function summarizeOverviewError(error: unknown): string {
  if (error instanceof DashboardApiError) {
    if (error.status !== undefined) {
      const statusText = error.statusText ? ` ${error.statusText}` : "";
      return `Dashboard API returned ${error.status}${statusText}.`;
    }
    return "Dashboard API could not be reached.";
  }
  return "Overview data could not be loaded.";
}

async function loadOverview(): Promise<{ overview: OverviewPayload; error: string | null }> {
  try {
    return { overview: await getOverview(), error: null };
  } catch (error) {
    if (isNextDynamicServerUsageError(error)) {
      throw error;
    }
    console.error("Failed to load dashboard overview", error);
    return { overview: EMPTY_OVERVIEW, error: summarizeOverviewError(error) };
  }
}

/** Side panels are optional: a missing agent database must not take the page down. */
async function optional<T>(load: () => Promise<T>): Promise<T | null> {
  try {
    return await load();
  } catch (error) {
    if (isNextDynamicServerUsageError(error)) {
      throw error;
    }
    return null;
  }
}

const titleCase = (value: string) => value.charAt(0).toUpperCase() + value.slice(1);
const compactUsd = (value: number) => formatMoney(value, true);

function Tile({
  label,
  action,
  className,
  children,
  delay = 0
}: {
  label: string;
  action?: { href: string; text: string };
  className?: string;
  children: ReactNode;
  delay?: number;
}) {
  return (
    <section className={clsx("bento-card animate-rise-in flex flex-col", className)} style={{ animationDelay: `${delay}ms` }}>
      <div className="mb-4 flex items-center justify-between gap-3">
        <h2 className="bento-label">{label}</h2>
        {action ? (
          <Link href={action.href} className="text-xs font-semibold text-accent hover:underline">
            {action.text} &rarr;
          </Link>
        ) : null}
      </div>
      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </section>
  );
}

function SectionHeading({ title, blurb, links }: { title: string; blurb: string; links: Array<{ href: string; text: string }> }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3 border-t border-slate-200/70 pt-6">
      <div className="min-w-0">
        <h2 className="flex items-center gap-3 text-xl font-semibold tracking-tight text-steel">
          <span aria-hidden className="h-5 w-1.5 rounded-full bg-gradient-to-b from-accent to-accent2" />
          {title}
        </h2>
        <p className="mt-1 max-w-2xl text-sm text-slate-500">{blurb}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        {links.map((link) => (
          <Link
            key={link.href}
            href={link.href}
            className="rounded-full border border-slate-200 bg-white px-3.5 py-1.5 text-xs font-semibold text-slate-700 transition hover:border-accent/60 hover:text-accent"
          >
            {link.text}
          </Link>
        ))}
      </div>
    </div>
  );
}

const DOT = { positive: "bg-emerald-500", warning: "bg-amber-500", negative: "bg-red-500", neutral: "bg-slate-400" } as const;

function AgentRow({ name, href, state, detail }: { name: string; href: string; state: { label: string; tone: keyof typeof DOT }; detail: string }) {
  return (
    <Link href={href} className="flex items-center gap-3 rounded-2xl border border-slate-100 bg-slate-50/60 px-3.5 py-3 transition hover:border-accent/40">
      <span className={clsx(state.tone === "positive" ? "live-dot" : "inline-flex h-2 w-2 rounded-full", DOT[state.tone])} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-semibold text-steel">{name}</span>
        <span className="block truncate text-xs text-slate-500">{detail}</span>
      </span>
      <Badge tone={state.tone}>{state.label.replace(/^Agent /, "").replace(/^./, (c) => c.toUpperCase())}</Badge>
    </Link>
  );
}

function agentDetail(agent: AgentStatus | undefined): string {
  if (!agent) {
    return "No data yet";
  }
  return agent.lastTickAt ? `Last check-in ${shortTime(agent.lastTickAt)}` : "Has not checked in yet";
}

export default async function HomePage() {
  const [{ overview, error }, stocks, follow, politicians, weather] = await Promise.all([
    loadOverview(),
    optional(getStocks),
    optional(getFollow),
    optional(getPoliticians),
    optional(getWeather)
  ]);
  const latestVisibleAnalysis = overview.recentAnalysis.find((analysis) => analysis.status !== "failed") || null;

  // ---- Paper accounts (stock agent + follow bots) ----
  const stockAccount = stocks?.account ?? null;
  const followAccount = follow?.account ?? null;
  const equity = (stockAccount?.equity ?? 0) + (followAccount?.equity ?? 0);
  const starting = (stockAccount?.startingCash ?? 0) + (followAccount?.startingCash ?? 0);
  const totalReturn = equity - starting;
  const totalReturnPct = starting > 0 ? (totalReturn / starting) * 100 : 0;
  const dayChange = (stockAccount?.dayChange ?? 0) + (followAccount?.dayChange ?? 0);
  const invested = (stockAccount?.positionsValue ?? 0) + (followAccount?.positionsValue ?? 0);
  const cash = (stockAccount?.cash ?? 0) + (followAccount?.cash ?? 0);
  const deployedPct = equity > 0 ? (invested / equity) * 100 : 0;
  const hasAccounts = Boolean(stockAccount || followAccount);
  const curve = (stocks?.equityCurve ?? []).slice(-90).map((point) => point.value);

  // ---- Where the money is ----
  const mix: MixSlice[] = [];
  for (const sleeve of stocks?.sleeves ?? []) {
    if (sleeve.book === "main" && sleeve.value > 0) {
      mix.push({ label: titleCase(sleeve.name), value: sleeve.value, display: compactUsd(sleeve.value) });
    }
  }
  if ((followAccount?.positionsValue ?? 0) > 0) {
    mix.push({ label: "Follow bots", value: followAccount!.positionsValue, display: compactUsd(followAccount!.positionsValue) });
  }
  mix.sort((a, b) => b.value - a.value);
  const visibleMix = mix.slice(0, 4);
  const restValue = mix.slice(4).reduce((sum, slice) => sum + slice.value, 0);
  if (restValue > 0) {
    visibleMix.push({ label: "Other", value: restValue, display: compactUsd(restValue) });
  }
  if (cash > 0) {
    visibleMix.push({ label: "Cash", value: cash, display: compactUsd(cash) });
  }
  const mixTotal = visibleMix.reduce((sum, slice) => sum + slice.value, 0);

  // ---- How often each strategy wins ----
  const hitRows: BarRow[] = [];
  for (const sleeve of stocks?.sleeves ?? []) {
    hitRows.push({
      label: `${titleCase(sleeve.name)}${sleeve.book === "shadow" ? " (trial)" : ""}`,
      value: sleeve.closedTrades > 0 ? sleeve.winRate : null,
      display: sleeve.closedTrades > 0 && sleeve.winRate !== null ? `${sleeve.winRate.toFixed(0)}%` : "No trades yet",
      note: sleeve.closedTrades > 0 ? `${sleeve.closedTrades} closed` : undefined
    });
  }
  if (followAccount) {
    hitRows.push({
      label: "Follow bots",
      value: followAccount.closedTrades > 0 ? followAccount.winRate : null,
      display: followAccount.closedTrades > 0 ? `${followAccount.winRate.toFixed(0)}%` : "No trades yet",
      note: followAccount.closedTrades > 0 ? `${followAccount.closedTrades} closed` : undefined
    });
  }
  // ---- Weather model ----
  const weatherKinds = weather?.model?.kinds ?? [];
  const weatherRows: BarRow[] = weatherKinds.map((kind) => ({
    label: `Daily ${kind.kind}s`,
    value: kind.scoreImprovementPct !== null ? Math.max(0, kind.scoreImprovementPct) : null,
    display: kind.scoreImprovementPct !== null ? `${signedPercent(kind.scoreImprovementPct, 1)} better` : "Not scored",
    note: kind.inUse ? "in use" : "held back"
  }));
  const mlCandidates = (weather?.scan.candidates ?? []).filter((candidate) => candidate.usedMl).length;

  // ---- Live activity across every agent ----
  const activity: Array<{ at: string; source: string; text: string; href: string }> = [];
  for (const decision of stocks?.decisions ?? []) {
    if (decision.at) {
      activity.push({ at: decision.at, source: `Stocks - ${decision.sleeve}`, text: decision.detail, href: "/stocks" });
    }
  }
  for (const signal of follow?.signals ?? []) {
    const at = signal.seenAt ?? signal.tradedAt;
    if (at) {
      activity.push({ at, source: `Follow - ${signal.account}`, text: `${titleCase(signal.decision)}: ${signal.side} ${signal.outcome} - ${signal.title}`, href: "/follow" });
    }
  }
  for (const trade of (politicians?.followedTrades.length ? politicians.followedTrades : politicians?.trades ?? []).slice(0, 12)) {
    const at = trade.publishedAt ?? trade.filedOn;
    if (at) {
      activity.push({
        at,
        source: `Congress - ${trade.politician}`,
        text: `${titleCase(trade.side)} ${trade.symbol ?? trade.issuer}${trade.amountRange ? ` (${trade.amountRange})` : ""}`,
        href: "/politicians"
      });
    }
  }
  activity.sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime());

  const runtimeMode = String(overview.runtime?.mode ?? "paper");
  const kalshiState =
    error !== null
      ? { label: "Offline", tone: "negative" as const }
      : runtimeMode === "live"
        ? { label: "Live", tone: "warning" as const }
        : { label: titleCase(runtimeMode), tone: "positive" as const };

  const kalshiStats = [
    { label: "Open positions", value: String(overview.metrics.activePositions) },
    { label: "Open exposure", value: formatMoney(overview.metrics.openExposure) },
    { label: "Realized P&L", value: formatMoney(overview.metrics.realizedPnl), tone: overview.metrics.realizedPnl >= 0 ? "text-emerald-600" : "text-red-600" },
    { label: "Trades logged", value: String(overview.metrics.totalTrades) },
    { label: "AI spend today", value: formatMoney(overview.metrics.todayAiCost) }
  ];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="bento-label text-accent">Command center</p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-steel sm:text-3xl">Kalshi and stocks, live</h1>
        </div>
        <AgentAutoRefresh seconds={20} />
      </div>

      {error ? (
        <Panel eyebrow="Dashboard API" title="Kalshi data is temporarily unavailable" className="border-red-200 bg-red-50/90">
          <p className="max-w-3xl text-sm leading-6 text-red-800">{error} Kalshi tiles show empty values until the API responds.</p>
        </Panel>
      ) : null}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:gap-5">
        {/* Hero: total paper equity */}
        <section className="relative overflow-hidden rounded-3xl bg-hero p-6 text-accent-ink shadow-glow animate-rise-in lg:col-span-7 lg:lay-compact:col-span-6 lg:lay-top:col-span-8">
          <span aria-hidden className="pointer-events-none absolute -right-24 -top-28 h-80 w-80 animate-drift rounded-full bg-white/20 blur-3xl" />
          <span aria-hidden className="pointer-events-none absolute -bottom-32 left-10 h-72 w-72 animate-drift rounded-full bg-black/20 blur-3xl [animation-delay:-6s]" />
          <span aria-hidden className="pointer-events-none absolute inset-y-0 left-0 w-1/3 animate-sheen bg-gradient-to-r from-transparent via-white/15 to-transparent" />
          <div className="relative flex h-full flex-col">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-[11px] font-semibold uppercase tracking-[0.24em] opacity-75">Total paper equity</p>
              <span className="inline-flex items-center gap-2 rounded-full bg-black/15 px-3 py-1 text-xs font-semibold">
                <span className="live-dot bg-current" />
                Practice money - no real orders
              </span>
            </div>
            {hasAccounts ? (
              <>
                <p className="mt-4 text-5xl font-semibold tracking-tight sm:text-6xl">
                  <CountUp value={equity} prefix="$" />
                </p>
                <div className="mt-3 flex flex-wrap items-center gap-2 text-sm font-semibold">
                  <span className="rounded-full bg-black/15 px-3 py-1">
                    {signedMoney(totalReturn)} ({signedPercent(totalReturnPct)}) since start
                  </span>
                  <span className="rounded-full bg-black/15 px-3 py-1">{signedMoney(dayChange)} today</span>
                </div>
                <div className="mt-4 text-current">
                  <Sparkline values={curve} height={72} />
                </div>
                <dl className="mt-4 grid grid-cols-3 gap-3 border-t border-current/15 pt-4 text-sm">
                  <div>
                    <dt className="text-[10px] font-semibold uppercase tracking-[0.2em] opacity-70">Stock agent</dt>
                    <dd className="mt-1 text-lg font-semibold tabular-nums">{stockAccount ? compactUsd(stockAccount.equity) : "-"}</dd>
                  </div>
                  <div>
                    <dt className="text-[10px] font-semibold uppercase tracking-[0.2em] opacity-70">Follow bots</dt>
                    <dd className="mt-1 text-lg font-semibold tabular-nums">{followAccount ? compactUsd(followAccount.equity) : "-"}</dd>
                  </div>
                  <div>
                    <dt className="text-[10px] font-semibold uppercase tracking-[0.2em] opacity-70">Kalshi realized</dt>
                    <dd className="mt-1 text-lg font-semibold tabular-nums">{formatMoney(overview.metrics.realizedPnl)}</dd>
                  </div>
                </dl>
              </>
            ) : (
              <div className="mt-6">
                <p className="text-3xl font-semibold tracking-tight">No paper accounts yet</p>
                <p className="mt-2 max-w-md text-sm opacity-80">
                  Start the stock agent with <code className="rounded bg-black/15 px-1.5 py-0.5">python cli.py stocks run</code> and its account value will appear here.
                </p>
              </div>
            )}
          </div>
        </section>

        <Tile label="Agents" className="lg:col-span-5 lg:lay-compact:col-span-6 lg:lay-top:col-span-4" delay={120}>
          <div className="space-y-2.5">
            <AgentRow
              name="Kalshi bot"
              href="/live-trade"
              state={kalshiState}
              detail={`${overview.metrics.activePositions} open positions - ${overview.metrics.totalTrades} trades logged`}
            />
            <AgentRow name="Stock agent" href="/stocks" state={stocks ? describeAgent(stocks.agent) : { label: "No data", tone: "neutral" }} detail={agentDetail(stocks?.agent)} />
            <AgentRow name="Follow bots" href="/follow" state={follow ? describeAgent(follow.agent) : { label: "No data", tone: "neutral" }} detail={agentDetail(follow?.agent)} />
            <AgentRow
              name="Congress tracker"
              href="/politicians"
              state={politicians?.available ? (politicians.error ? { label: "Feed error", tone: "warning" } : { label: "Tracking", tone: "positive" }) : { label: "No data", tone: "neutral" }}
              detail={politicians?.available ? `${politicians.totalTrades.toLocaleString("en-US")} disclosures - synced ${shortTime(politicians.lastSuccessAt)}` : "Run python cli.py stocks politicians"}
            />
          </div>
        </Tile>

        <Tile label="Live activity" className="lg:col-span-12" delay={300}>
          {activity.length > 0 ? (
            <ol className="grid gap-x-8 gap-y-2 lg:grid-cols-2">
              {activity.slice(0, 8).map((item, index) => (
                <li key={`${item.at}-${index}`} className="relative animate-rise-in pl-6" style={{ animationDelay: `${340 + index * 60}ms` }}>
                  <span aria-hidden className={clsx("absolute left-0 top-1.5 h-[11px] w-[11px] rounded-full border-2 border-white", index === 0 ? "bg-accent" : "bg-slate-300")} />
                  <Link href={item.href} className="block rounded-xl px-2 py-1 transition hover:bg-slate-50">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500">
                      {shortTime(item.at)} - <span className="text-accent">{item.source}</span>
                    </p>
                    <p className="mt-0.5 line-clamp-2 text-sm text-slate-700">{item.text}</p>
                  </Link>
                </li>
              ))}
            </ol>
          ) : (
            <p className="text-sm text-slate-500">No agent activity recorded yet.</p>
          )}
        </Tile>

      </div>

      <SectionHeading
        title="Stocks"
        blurb="The stock agent, the politician tracker and the bots that copy other traders - all on practice money."
        links={[
          { href: "/stocks", text: "Stock agent" },
          { href: "/politicians", text: "Politicians" },
          { href: "/follow", text: "Follow bots" }
        ]}
      />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:gap-5">
        <Tile label="Capital deployed" className="lg:col-span-4" delay={60}>
          <div className="flex flex-1 flex-col items-center justify-center">
            <RadialGauge
              value={deployedPct}
              label="Invested"
              caption={hasAccounts ? `${compactUsd(invested)} in positions, ${compactUsd(cash)} in cash` : "Waiting for the first account snapshot"}
            />
            <div className="mt-4 grid w-full grid-cols-2 gap-3 text-center">
              <div className="rounded-2xl bg-slate-50 px-3 py-2.5">
                <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-500">Vs S&amp;P 500</p>
                <p className={clsx("mt-1 text-lg font-semibold tabular-nums", stocks?.benchmark ? (stocks.benchmark.accountReturnPct - stocks.benchmark.returnPct >= 0 ? "text-emerald-600" : "text-red-600") : "text-slate-500")}>
                  {stocks?.benchmark ? signedPercent(stocks.benchmark.accountReturnPct - stocks.benchmark.returnPct) : "-"}
                </p>
              </div>
              <div className="rounded-2xl bg-slate-50 px-3 py-2.5">
                <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-500">Worst drop</p>
                <p className="mt-1 text-lg font-semibold tabular-nums text-steel">
                  {stocks?.maxDrawdownPct !== undefined ? `-${Math.abs(stocks.maxDrawdownPct).toFixed(1)}%` : "-"}
                </p>
              </div>
            </div>
          </div>
        </Tile>

        <Tile label="Where the stock money is" className="lg:col-span-4" delay={180}>
          {mixTotal > 0 ? (
            <div className="flex flex-1 items-center">
              <Donut slices={visibleMix} centerLabel="Total" centerValue={compactUsd(mixTotal)} />
            </div>
          ) : (
            <p className="text-sm text-slate-500">Nothing is invested yet. The split appears once an agent holds a position.</p>
          )}
        </Tile>

        <Tile label="Win rate by strategy" className="lg:col-span-4" delay={240}>
          {hitRows.length > 0 ? (
            <BarList rows={hitRows} marker={{ at: 50, label: "the 50% break-even line" }} />
          ) : (
            <p className="text-sm text-slate-500">Win rates appear after the first trades close.</p>
          )}
        </Tile>

      </div>

      <SectionHeading
        title="Kalshi"
        blurb="Prediction-market trading: the weather model, live markets and what the Kalshi bot is holding."
        links={[
          { href: "/live-trade", text: "Live trade" },
          { href: "/weather", text: "Weather" },
          { href: "/markets", text: "Markets" },
          { href: "/portfolio", text: "Portfolio" }
        ]}
      />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12 lg:gap-5">
        <section className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:col-span-12 lg:grid-cols-5 lg:gap-5">
          {kalshiStats.map((stat, index) => (
            <div key={stat.label} className="bento-card animate-rise-in !rounded-2xl !p-4" style={{ animationDelay: `${420 + index * 50}ms` }}>
              <p className="bento-label">{stat.label}</p>
              <p className={clsx("mt-2 text-2xl font-semibold tabular-nums tracking-tight", stat.tone ?? "text-steel")}>{stat.value}</p>
            </div>
          ))}
        </section>
        <Tile label="Weather model" action={{ href: "/weather", text: "Details" }} className="lg:col-span-5" delay={360}>
          {weather?.model ? (
            <div className="flex flex-1 flex-col gap-4">
              <p className="text-sm text-slate-600">
                Forecast error versus the plain forecast on days the model never saw. Trained {weather.model.ageDays !== null && weather.model.ageDays >= 1 ? `${weather.model.ageDays.toFixed(0)} days ago` : "today"} on {weather.model.stations.length} stations.
              </p>
              <BarList rows={weatherRows} max={50} />
              <div className="mt-auto grid grid-cols-2 gap-3 text-center">
                <div className="rounded-2xl bg-slate-50 px-3 py-2.5">
                  <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-500">Last scan</p>
                  <p className="mt-1 text-sm font-semibold text-steel">{shortTime(weather.scan.scannedAt)}</p>
                </div>
                <div className="rounded-2xl bg-slate-50 px-3 py-2.5">
                  <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-500">Candidates using it</p>
                  <p className="mt-1 text-sm font-semibold tabular-nums text-steel">
                    {mlCandidates} of {weather.scan.candidates.length}
                  </p>
                </div>
              </div>
            </div>
          ) : (
            <p className="text-sm text-slate-500">
              No trained model yet. Run <code className="rounded bg-slate-100 px-1.5 py-0.5">python cli.py weather-ml train</code>.
            </p>
          )}
        </Tile>

        <div className="lg:col-span-7">
          <Panel eyebrow="Open Positions" title="What the Kalshi bot is holding now">
          <div className="space-y-3">
            {overview.positions.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-200 p-4 text-sm text-slate-500">No open positions right now.</div>
            ) : null}
            {overview.positions.slice(0, 5).map((position) => (
              <div key={`${position.id}-${position.market_id}`} className="rounded-2xl border border-slate-100 bg-slate-50/50 p-4">
                <div className="flex items-start justify-between gap-4">
                  <div className="min-w-0">
                    <p className="truncate font-medium text-steel">{position.market_id}</p>
                    <p className="mt-1 text-sm text-slate-500">
                      {position.side} - {position.strategy || "strategy n/a"}
                    </p>
                    <p className="mt-2 text-xs uppercase tracking-[0.18em] text-slate-400">Entered {formatTimestamp(position.timestamp)}</p>
                  </div>
                  <p className="text-sm font-semibold tabular-nums text-slate-700">{formatMoney(position.entry_price * position.quantity)}</p>
                </div>
              </div>
            ))}
            {overview.trades.slice(0, 3).map((trade) => (
              <div key={`trade-${trade.id}-${trade.market_id}`} className="flex items-center justify-between gap-4 rounded-2xl border border-slate-100 p-3 text-sm">
                <div className="min-w-0">
                  <p className="truncate font-medium text-steel">{trade.market_id}</p>
                  <p className="text-xs text-slate-500">
                    Closed {formatTimestamp(trade.exit_timestamp)} - {trade.side}
                  </p>
                </div>
                <p className={clsx("font-semibold tabular-nums", trade.pnl >= 0 ? "text-emerald-700" : "text-red-700")}>{formatMoney(trade.pnl)}</p>
              </div>
            ))}
          </div>
        </Panel>
        </div>
      </div>

      <LiveBtcStrip initialValue={overview.liveBtc} />
      <LiveScoresStrip initialValue={overview.liveScores} />

      <section className="grid gap-5 lg:grid-cols-[1.2fr_0.8fr]">
        <Panel eyebrow="Ranked Markets" title="Fast path into detail pages">
          <MarketTable items={overview.rankedMarkets} title="Open markets" />
        </Panel>
        <Panel eyebrow="Latest Analysis" title="Manual-first AI review">
          <AnalysisResultCard title="Most recent request" analysis={latestVisibleAnalysis} />
        </Panel>
      </section>

      <RuntimeModePanel source={overview} title="Configured trading mode" />
    </div>
  );
}
