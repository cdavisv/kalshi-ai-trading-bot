import { AgentAutoRefresh } from "../../components/agent-auto-refresh";
import { LineChart } from "../../components/charts";
import { Badge, EmptyState, Panel, StatCard } from "../../components/ui";
import { describeAgent, getStocks, shortTime, signedMoney, signedPercent, type StockPosition, type StocksPayload } from "../../lib/agents";
import { formatMoney } from "../../lib/format";

export const dynamic = "force-dynamic";

function tone(value: number): "positive" | "negative" | "default" {
  return value > 0 ? "positive" : value < 0 ? "negative" : "default";
}

function gainClass(value: number): string {
  return value > 0 ? "text-signal" : value < 0 ? "text-rose" : "text-slate-600";
}

function PositionsTable({ positions }: { positions: StockPosition[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[520px] text-sm">
        <thead>
          <tr className="text-left text-xs uppercase tracking-[0.18em] text-slate-400">
            <th className="pb-2 pr-3 font-semibold">Stock</th>
            <th className="pb-2 pr-3 font-semibold">Why it holds it</th>
            <th className="pb-2 pr-3 text-right font-semibold">Value</th>
            <th className="pb-2 text-right font-semibold">Gain</th>
          </tr>
        </thead>
        <tbody>
          {positions.map((p) => (
            <tr key={`${p.book}-${p.symbol}`} className="border-t border-slate-100 align-top">
              <td className="py-2 pr-3">
                <span className="font-semibold text-steel">{p.symbol}</span>
                <div className="text-xs text-slate-500">
                  {p.sleeve} - {p.quantity.toLocaleString("en-US", { maximumFractionDigits: 2 })} sh @ {formatMoney(p.avgPrice)}
                </div>
              </td>
              <td className="py-2 pr-3 text-slate-600">
                {p.reason || "-"}
                {p.stopPrice ? <div className="text-xs text-slate-400">sells if it falls to {formatMoney(p.stopPrice)}</div> : null}
              </td>
              <td className="py-2 pr-3 text-right tabular-nums">{formatMoney(p.marketValue)}</td>
              <td className={`py-2 text-right tabular-nums ${gainClass(p.unrealizedPnl)}`}>
                {signedMoney(p.unrealizedPnl)}
                <div className="text-xs">{signedPercent(p.unrealizedPct)}</div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function NotRunning({ error }: { error?: string }) {
  return (
    <Panel eyebrow="Stocks" title="Stock paper trading">
      <EmptyState
        title={error ? "Could not load the stock account" : "The stock agent has not run yet"}
        body={error ?? "Start it from the project folder with:  python cli.py stocks run   (paper money only - it never places real orders)."}
      />
    </Panel>
  );
}

export default async function StocksPage() {
  let data: StocksPayload;
  try {
    data = await getStocks();
  } catch (error) {
    return <NotRunning error={error instanceof Error ? error.message : "The dashboard API is not reachable."} />;
  }
  if (!data.available || !data.account) {
    return <NotRunning />;
  }

  const account = data.account;
  const agent = describeAgent(data.agent);
  const dayChange = account.dayChange ?? 0;

  return (
    <div className="space-y-6">
      <Panel>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-xs uppercase tracking-[0.35em] text-slate-400">Stocks - paper money</p>
            <h2 className="mt-2 text-xl font-semibold text-steel">Stock trading agent</h2>
            <p className="mt-1 text-sm text-slate-600">
              {data.lastReviewAt ? (
                <>
                  Last reviewed <span className="font-semibold text-steel">{data.symbolsReviewed} stocks</span> at{" "}
                  <span className="font-semibold text-steel">{shortTime(data.lastReviewAt)}</span>
                  {data.regime ? ` - market is ${data.regime}` : ""}
                </>
              ) : (
                "No stocks reviewed yet - the first review runs when the market opens (9:30 AM ET)."
              )}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Badge tone={agent.tone}>{agent.label}</Badge>
            <AgentAutoRefresh />
          </div>
        </div>
        {data.agent.status === "stopped" || data.agent.status === "error" ? (
          <p className="mt-3 rounded-2xl bg-amber-50 px-4 py-3 text-sm text-amber-800">
            The agent last checked in at {shortTime(data.agent.lastTickAt)}. Prices and positions below are from then. Restart it with{" "}
            <code>python cli.py stocks run</code>.{data.agent.error ? ` Last error: ${data.agent.error}` : ""}
          </p>
        ) : null}
        <div className="mt-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-6">
          <StatCard label="Account value" value={formatMoney(account.equity)} helpText={`Started with ${formatMoney(account.startingCash)}`} />
          <StatCard
            label="Total gain"
            value={signedMoney(account.totalReturn)}
            tone={tone(account.totalReturn)}
            helpText={`${signedPercent(account.totalReturnPct)} since the start`}
          />
          <StatCard label="Today" value={signedMoney(dayChange)} tone={tone(dayChange)} helpText={signedPercent(account.dayChangePct ?? 0)} />
          <StatCard
            label="Closed trades"
            value={String(account.closedTrades)}
            helpText={account.closedTrades ? `${account.winRate.toFixed(0)}% won - ${signedMoney(account.realizedPnl)} realized` : "None yet"}
          />
          <StatCard
            label={`Vs ${data.benchmark?.symbol ?? "SPY"}`}
            value={data.benchmark ? signedPercent(data.benchmark.accountReturnPct - data.benchmark.returnPct) : "-"}
            tone={data.benchmark ? tone(data.benchmark.accountReturnPct - data.benchmark.returnPct) : "default"}
            helpText={
              data.benchmark
                ? `Agent ${signedPercent(data.benchmark.accountReturnPct)}, index ${signedPercent(data.benchmark.returnPct)} since ${shortTime(data.benchmark.since).split(",")[0]}`
                : "Compares with the index once the agent has run"
            }
          />
          <StatCard
            label="Worst drop"
            value={`${(data.maxDrawdownPct ?? 0).toFixed(1)}%`}
            tone={(data.maxDrawdownPct ?? 0) < -10 ? "negative" : "default"}
            helpText="Largest fall from a peak"
          />
        </div>
      </Panel>

      <div className="grid gap-6 xl:grid-cols-[2fr_1fr]">
        <Panel eyebrow="Performance" title="Account value over time">
          {data.equityCurve.length > 1 ? (
            <LineChart
              title=""
              multiDay
              data={data.equityCurve}
              yAxisLabel="USD"
              seriesName="Agent"
              tone={account.totalReturn >= 0 ? "positive" : "negative"}
              compare={
                data.equityCurve.some((point) => point.benchmark != null)
                  ? { name: `Same money in ${data.benchmark?.symbol ?? "SPY"}`, values: data.equityCurve.map((point) => point.benchmark ?? null) }
                  : undefined
              }
            />
          ) : (
            <EmptyState title="No history yet" body="The chart fills in as the agent runs during market hours." />
          )}
        </Panel>
        <Panel eyebrow="Activity" title="Latest decisions">
          {data.decisions.length ? (
            <ul className="max-h-[340px] space-y-3 overflow-y-auto pr-1 text-sm">
              {data.decisions.slice(0, 25).map((d) => (
                <li key={d.id} className="border-b border-slate-100 pb-3 last:border-0">
                  <p className="text-xs text-slate-400">
                    {shortTime(d.at)} - {d.sleeve}
                  </p>
                  <p className="text-slate-700">{d.detail}</p>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="Nothing yet" body="Decisions appear here as soon as the agent acts." />
          )}
        </Panel>
      </div>

      <div className="grid gap-6 xl:grid-cols-[3fr_2fr]">
        <Panel eyebrow="Holdings" title={`${data.positions.length} positions - ${formatMoney(account.cash)} cash`}>
          {data.positions.length ? <PositionsTable positions={data.positions} /> : <EmptyState title="All cash" body="The agent is not holding any stock right now." />}
        </Panel>
        <Panel eyebrow="Strategies" title="Who gets real money">
          <ul className="space-y-4 text-sm">
            {data.sleeves.map((s) => (
              <li key={s.name} className="border-b border-slate-100 pb-4 last:border-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold capitalize text-steel">{s.name}</span>
                  <Badge tone={s.book === "shadow" ? "warning" : "positive"}>{s.book === "shadow" ? "On trial - no real money" : "Real capital"}</Badge>
                  {s.targetWeight !== null && s.book !== "shadow" ? <span className="text-xs text-slate-500">target {(s.targetWeight * 100).toFixed(0)}% of account</span> : null}
                </div>
                <p className="mt-1 text-slate-600">{s.note}</p>
                <p className="mt-1 text-slate-500">
                  {formatMoney(s.value)} held - {s.closedTrades} closed trades - <span className={gainClass(s.realizedPnl)}>{signedMoney(s.realizedPnl)}</span>
                </p>
              </li>
            ))}
          </ul>
          <p className="mt-4 text-xs text-slate-400">
            A strategy that keeps losing is moved to trial (it keeps trading on paper only) and gets real capital back only after its trial record turns clearly positive.
          </p>
        </Panel>
      </div>

      <Panel eyebrow="Review log" title="Every stock, what the agent concluded, and when">
        {data.watchlist.length ? (
          <div className="overflow-x-auto">
            <p className="mb-3 text-xs leading-5 text-slate-500">
              {data.mlModel
                ? `ML score is a model's estimate of the chance a stock beats the S&P 500 over the next ${data.mlModel.horizonDays} trading days. ` +
                  (data.mlModel.auc === null
                    ? "It has not been tested on unseen data yet."
                    : data.mlModel.hasSkill
                      ? `On ${data.mlModel.testRows.toLocaleString()} examples it never saw, its top picks beat the index ${data.mlModel.topHitRatePct?.toFixed(0)}% of the time (all stocks ${data.mlModel.baseRatePct?.toFixed(0)}%).`
                      : `On ${data.mlModel.testRows.toLocaleString()} examples it never saw it did no better than chance (accuracy score ${data.mlModel.auc.toFixed(2)}, where 0.50 is a coin flip), so it is shown for reference and does not drive trades.`)
                : "ML score appears once the model is trained: python cli.py stocks ml train"}
            </p>
            <table className="w-full min-w-[780px] text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-[0.18em] text-slate-400">
                  <th className="pb-2 pr-3 font-semibold">Stock</th>
                  <th className="pb-2 pr-3 text-right font-semibold">Price</th>
                  <th className="pb-2 pr-3 text-right font-semibold">Today</th>
                  <th className="pb-2 pr-3 font-semibold">Conclusion</th>
                  <th className="pb-2 pr-3 text-right font-semibold">6-mo trend</th>
                  <th className="pb-2 pr-3 text-right font-semibold">News</th>
                  <th className="pb-2 pr-3 text-right font-semibold" title="Machine-learning model: chance this stock beats the S&P 500 over the next two weeks">ML score</th>
                  <th className="pb-2 font-semibold">Reviewed</th>
                </tr>
              </thead>
              <tbody>
                {data.watchlist.map((w) => (
                  <tr key={w.symbol} className="border-t border-slate-100">
                    <td className="py-2 pr-3">
                      <span className="font-semibold text-steel">{w.symbol}</span>
                      {w.name ? <div className="max-w-[180px] truncate text-xs text-slate-400">{w.name}</div> : null}
                    </td>
                    <td className="py-2 pr-3 text-right tabular-nums">{formatMoney(w.price)}</td>
                    <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(w.changePct ?? 0)}`}>{w.changePct === null ? "-" : signedPercent(w.changePct)}</td>
                    <td className="py-2 pr-3 text-slate-700">{w.verdict}</td>
                    <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(w.momentumPct ?? 0)}`}>{w.momentumPct === null ? "-" : signedPercent(w.momentumPct, 0)}</td>
                    <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(w.newsScore ?? 0)}`}>
                      {w.newsScore === null || w.newsScore === 0 ? "-" : w.newsScore > 0.15 ? "positive" : w.newsScore < -0.15 ? "negative" : "mixed"}
                    </td>
                    <td className="py-2 pr-3 text-right tabular-nums text-slate-600">{w.mlScore === null || w.mlScore === undefined ? "-" : `${(w.mlScore * 100).toFixed(0)}%`}</td>
                    <td className="whitespace-nowrap py-2 text-xs text-slate-500">{shortTime(w.reviewedAt)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No reviews yet" body="Each stock the agent looks at is listed here with its conclusion and the time it was reviewed." />
        )}
      </Panel>

      <div className="grid gap-6 xl:grid-cols-2">
        <Panel eyebrow="History" title="Recently closed trades">
          {data.closedTrades.length ? (
            <ul className="max-h-[360px] space-y-2 overflow-y-auto pr-1 text-sm">
              {data.closedTrades.map((t) => (
                <li key={t.id} className="flex items-start justify-between gap-3 border-b border-slate-100 pb-2 last:border-0">
                  <div>
                    <span className="font-semibold text-steel">{t.symbol}</span>{" "}
                    <span className="text-xs text-slate-400">
                      {t.sleeve}
                      {t.book === "shadow" ? " (trial)" : ""} - {shortTime(t.closedAt)}
                    </span>
                    <div className="text-slate-600">{t.reason}</div>
                  </div>
                  <div className={`whitespace-nowrap text-right tabular-nums ${gainClass(t.pnl)}`}>
                    {signedMoney(t.pnl, 2)}
                    <div className="text-xs">{signedPercent(t.pnlPct)}</div>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="No closed trades yet" body="Sold positions show up here with the reason they were sold." />
          )}
        </Panel>
        <Panel eyebrow="News" title="Headlines the agent read">
          {data.news.length ? (
            <ul className="max-h-[360px] space-y-2 overflow-y-auto pr-1 text-sm">
              {data.news.map((n, index) => (
                <li key={`${n.symbol}-${index}`} className="border-b border-slate-100 pb-2 last:border-0">
                  <span className="font-semibold text-steel">{n.symbol}</span> <span className="text-xs text-slate-400">{shortTime(n.publishedAt)}</span>
                  <div className={(n.sentiment ?? 0) < -0.15 ? "text-rose" : (n.sentiment ?? 0) > 0.15 ? "text-signal" : "text-slate-600"}>
                    {n.link ? (
                      <a href={n.link} target="_blank" rel="noreferrer" className="hover:underline">
                        {n.title}
                      </a>
                    ) : (
                      n.title
                    )}
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="No headlines yet" body="Headlines are pulled while the agent runs." />
          )}
        </Panel>
      </div>

      {data.shadowPositions.length ? (
        <Panel eyebrow="Trial book" title="Paper-only trial positions (not counted in the account)">
          <PositionsTable positions={data.shadowPositions} />
        </Panel>
      ) : null}
    </div>
  );
}
