import { AgentAutoRefresh } from "../../components/agent-auto-refresh";
import { Badge, DataTable, EmptyState, Panel, StatCard } from "../../components/ui";
import { getPoliticians, shortTime, signedMoney, signedPercent, type CongressTrade, type PoliticiansPayload } from "../../lib/agents";
import { formatMoney } from "../../lib/format";

export const dynamic = "force-dynamic";

function gainClass(value: number): string {
  return value > 0 ? "text-signal" : value < 0 ? "text-rose" : "text-slate-600";
}

function partyLabel(party: string, state: string): string {
  const letter = party ? party[0].toUpperCase() : "?";
  return state ? `${letter}-${state}` : letter;
}

function partyClass(party: string): string {
  if (party.startsWith("dem")) {
    return "bg-blue-100 text-blue-700";
  }
  if (party.startsWith("rep")) {
    return "bg-red-100 text-red-700";
  }
  return "bg-slate-100 text-slate-700";
}

function ownerLabel(owner: string): string {
  switch (owner) {
    case "spouse":
      return " - spouse's account";
    case "child":
      return " - child's account";
    case "joint":
      return " - joint account";
    default:
      return "";
  }
}

function compactMoney(value: number): string {
  if (value >= 1_000_000) {
    return `$${(value / 1_000_000).toFixed(1)}M`;
  }
  if (value >= 1_000) {
    return `$${Math.round(value / 1_000)}K`;
  }
  return formatMoney(value);
}

function SideBadge({ side }: { side: string }) {
  const tone = side === "buy" ? "positive" : side === "sell" ? "negative" : "neutral";
  return <Badge tone={tone}>{side === "buy" ? "Bought" : side === "sell" ? "Sold" : side || "Other"}</Badge>;
}

function TradesTable({ trades, showPolitician = true }: { trades: CongressTrade[]; showPolitician?: boolean }) {
  return (
    <DataTable
      minWidth={showPolitician ? 860 : 700}
      head={[
        { label: "Made public" },
        ...(showPolitician ? [{ label: "Politician" }] : []),
        { label: "Action" },
        { label: "Asset" },
        { label: "Amount", align: "right" as const },
        { label: "Traded" },
        { label: "Since public vs market", align: "right" as const }
      ]}
    >
      {trades.map((t) => (
        <tr key={t.id} className="align-top">
          <td className="whitespace-nowrap py-2.5 pr-3 text-slate-600">{shortTime(t.publishedAt)}</td>
          {showPolitician ? (
            <td className="py-2.5 pr-3">
              <span className="font-semibold text-steel">{t.politician}</span>{" "}
              <span className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${partyClass(t.party)}`}>{partyLabel(t.party, t.state)}</span>
              {t.followed ? <span className="ml-1 text-xs font-semibold text-signal">following</span> : null}
              <div className="text-xs capitalize text-slate-400">
                {t.chamber}
                {ownerLabel(t.owner)}
              </div>
            </td>
          ) : null}
          <td className="py-2.5 pr-3">
            <SideBadge side={t.side} />
          </td>
          <td className="py-2.5 pr-3">
            <span className="font-semibold text-steel">{t.symbol ?? "-"}</span>
            <div className="max-w-[220px] truncate text-xs text-slate-500">
              {t.issuer || t.assetType}
              {!t.symbol && t.assetType ? ` (${t.assetType})` : ""}
            </div>
          </td>
          <td className="whitespace-nowrap py-2.5 pr-3 text-right tabular-nums text-slate-700">{t.amountRange}</td>
          <td className="whitespace-nowrap py-2.5 pr-3 text-slate-600">
            {t.tradedOn ?? "-"}
            <div className="text-xs text-slate-400">
              {t.reportingGapDays !== null ? `disclosed ${t.reportingGapDays} days later` : ""}
              {t.filingUrl ? (
                <>
                  {t.reportingGapDays !== null ? " - " : ""}
                  <a href={t.filingUrl} target="_blank" rel="noreferrer" className="text-signal hover:underline">
                    filing
                  </a>
                </>
              ) : null}
            </div>
          </td>
          <td className={`whitespace-nowrap py-2.5 text-right tabular-nums ${gainClass(t.excessReturnPct ?? 0)}`}>
            {t.excessReturnPct === null ? <span className="text-slate-400">-</span> : signedPercent(t.excessReturnPct, 1)}
          </td>
        </tr>
      ))}
    </DataTable>
  );
}

function NotRunning({ error }: { error?: string }) {
  return (
    <Panel eyebrow="Politicians" title="Politicians' stock trades">
      <EmptyState
        title={error ? "Could not load politician trades" : "No disclosures downloaded yet"}
        body={
          error ??
          "Download them from the project folder with:  python cli.py stocks politicians   (the stock agent also checks for new filings every 30 minutes while it runs)."
        }
      />
    </Panel>
  );
}

export default async function PoliticiansPage() {
  let data: PoliticiansPayload;
  try {
    data = await getPoliticians();
  } catch (error) {
    return <NotRunning error={error instanceof Error ? error.message : "The dashboard API is not reachable."} />;
  }
  if (!data.available) {
    return <NotRunning />;
  }

  const followed = data.members.filter((m) => m.followed);
  const others = data.members.filter((m) => !m.followed).slice(0, 25);
  const newest = data.trades[0]?.publishedAt ?? null;
  const onTrial = !data.sleeve || data.sleeve.book === "shadow";

  return (
    <div className="space-y-6">
      <Panel>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.28em] text-signal/80">Politicians - public disclosures</p>
            <h2 className="mt-1.5 text-xl font-semibold tracking-tight text-steel">What members of Congress are buying and selling</h2>
            <p className="mt-1 text-sm text-slate-600">
              Last checked for new filings <span className="font-semibold text-steel">{shortTime(data.lastSyncAt)}</span>. Source: {data.source}.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Badge tone={data.error ? "warning" : "positive"}>{data.error ? "Last check failed" : "Feed OK"}</Badge>
            <AgentAutoRefresh seconds={120} />
          </div>
        </div>
        {data.error ? (
          <p className="mt-3 rounded-2xl bg-amber-50 px-4 py-3 text-sm text-amber-800">
            The last check could not reach the disclosure feed ({data.error}). Showing what was stored at {shortTime(data.lastSuccessAt)}.
          </p>
        ) : null}
        <div className="mt-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Trades tracked" value={data.totalTrades.toLocaleString("en-US")} helpText={`${data.members.length} politicians`} />
          <StatCard label="Following" value={String(followed.length)} helpText={followed.map((m) => m.name).slice(0, 3).join(", ") || "Nobody yet"} />
          <StatCard label="Newest filing" value={newest ? shortTime(newest).split(",")[0] : "-"} helpText={newest ? shortTime(newest) : "None stored"} />
          <StatCard
            label="Copy strategy"
            value={onTrial ? "On trial" : "Real capital"}
            tone={onTrial ? "warning" : "positive"}
            helpText={
              data.sleeve && data.sleeve.closedTrades
                ? `${data.sleeve.closedTrades} closed, ${signedMoney(data.sleeve.realizedPnl)}`
                : `${data.positions.length} open paper positions`
            }
          />
        </div>
        <p className="mt-4 text-sm text-slate-500">
          Filings are public but late: the law allows up to 45 days between a trade and its disclosure, and amounts are reported as ranges. The
          &quot;since public vs market&quot; column measures each buy from the first close after it was published, against SPY over the same days -
          the only return a follower can actually earn.
        </p>
      </Panel>

      <Panel eyebrow="Following" title="Politicians the agent copies">
        {followed.length ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {followed.map((m) => (
              <div key={m.id} className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <p className="text-base font-semibold text-steel">{m.name}</p>
                    <p className="text-xs capitalize text-slate-500">{m.chamber}</p>
                  </div>
                  <span className={`rounded px-2 py-0.5 text-xs font-semibold ${partyClass(m.party)}`}>{partyLabel(m.party, m.state)}</span>
                </div>
                <dl className="mt-4 grid grid-cols-3 gap-2 text-sm">
                  <div>
                    <dt className="text-[11px] uppercase tracking-wide text-slate-400">Trades</dt>
                    <dd className="font-semibold tabular-nums text-steel">{m.trades}</dd>
                  </div>
                  <div>
                    <dt className="text-[11px] uppercase tracking-wide text-slate-400">Volume</dt>
                    <dd className="font-semibold tabular-nums text-steel">{compactMoney(m.volume)}</dd>
                  </div>
                  <div>
                    <dt className="text-[11px] uppercase tracking-wide text-slate-400">Vs market</dt>
                    <dd className={`font-semibold tabular-nums ${gainClass(m.avgExcessReturnPct ?? 0)}`}>
                      {m.avgExcessReturnPct === null ? "-" : signedPercent(m.avgExcessReturnPct, 1)}
                    </dd>
                  </div>
                </dl>
                <p className="mt-3 text-xs text-slate-500">
                  {m.scoredBuys
                    ? `${m.scoredBuys} disclosed buys measured; ${(m.beatMarketPct ?? 0).toFixed(0)}% beat the market after going public.`
                    : "No recent stock buys to measure yet."}{" "}
                  Last trade {m.lastTradedOn ?? "-"}. Followed because {m.followReason ?? "you chose to"}.
                </p>
              </div>
            ))}
          </div>
        ) : (
          <EmptyState title="Not following anyone" body="Follow someone with:  python cli.py stocks politicians --follow Pelosi" />
        )}
        <p className="mt-4 text-xs text-slate-400">
          Add or remove with <code>python cli.py stocks politicians --follow NAME</code> / <code>--unfollow NAME</code>. The agent also follows up to
          three members whose disclosed buys have clearly beaten the market.
        </p>
      </Panel>

      {data.followedTrades.length ? (
        <Panel eyebrow="Followed" title="Latest trades by the politicians you follow">
          <TradesTable trades={data.followedTrades.slice(0, 20)} />
        </Panel>
      ) : null}

      <div className="grid gap-6 xl:grid-cols-[3fr_2fr]">
        <Panel eyebrow="Copy strategy" title={onTrial ? "Paper positions copied from disclosures (trial only)" : "Positions copied from disclosures"}>
          {data.positions.length ? (
            <DataTable minWidth={480} head={[{ label: "Stock" }, { label: "Why" }, { label: "Value", align: "right" }, { label: "Gain", align: "right" }]}>
              {data.positions.map((p) => (
                <tr key={`${p.book}-${p.symbol}`} className="align-top">
                  <td className="py-2.5 pr-3 font-semibold text-steel">{p.symbol}</td>
                  <td className="py-2.5 pr-3 text-slate-600">{p.reason}</td>
                  <td className="py-2.5 pr-3 text-right tabular-nums">{formatMoney(p.marketValue)}</td>
                  <td className={`py-2.5 text-right tabular-nums ${gainClass(p.unrealizedPnl)}`}>
                    {signedMoney(p.unrealizedPnl)}
                    <div className="text-xs">{signedPercent(p.unrealizedPct)}</div>
                  </td>
                </tr>
              ))}
            </DataTable>
          ) : (
            <EmptyState
              title="Nothing copied yet"
              body="When a followed politician discloses a stock purchase of $15K or more, the stock agent paper-buys it within a week of the filing and sells when they disclose a sale, after 90 days, or at a 15% loss."
            />
          )}
          <p className="mt-4 text-xs text-slate-400">
            {data.sleeve?.note || "This strategy starts on trial: it trades on paper only and earns real (paper) capital after 30+ trades with a clearly positive record."}
          </p>
        </Panel>
        <Panel eyebrow="Last 90 days" title="Stocks the most politicians bought">
          {data.popular.length ? (
            <DataTable minWidth={360} head={[{ label: "Stock" }, { label: "Buyers", align: "right" }, { label: "Sellers", align: "right" }, { label: "Bought", align: "right" }]}>
              {data.popular.map((row) => (
                <tr key={row.symbol}>
                  <td className="py-2 pr-3">
                    <span className="font-semibold text-steel">{row.symbol}</span>
                    <div className="max-w-[180px] truncate text-xs text-slate-500">{row.issuer}</div>
                  </td>
                  <td className="py-2 pr-3 text-right tabular-nums text-signal">{row.buyers}</td>
                  <td className="py-2 pr-3 text-right tabular-nums text-rose">{row.sellers}</td>
                  <td className="py-2 text-right tabular-nums text-slate-700">{compactMoney(row.bought)}</td>
                </tr>
              ))}
            </DataTable>
          ) : (
            <EmptyState title="No stock purchases in the window" body="This fills in as filings are downloaded." />
          )}
        </Panel>
      </div>

      <Panel eyebrow="All filings" title="Latest disclosures from every member">
        {data.trades.length ? <TradesTable trades={data.trades.slice(0, 50)} /> : <EmptyState title="No filings stored" body="Run a sync to download them." />}
      </Panel>

      {others.length ? (
        <Panel eyebrow="Leaderboard" title="Most active traders in Congress (by disclosed volume)">
          <DataTable
            minWidth={640}
            head={[{ label: "Politician" }, { label: "Trades", align: "right" }, { label: "Volume", align: "right" }, { label: "Buys measured", align: "right" }, { label: "Avg vs market", align: "right" }, { label: "Last trade" }]}
          >
            {others.map((m) => (
              <tr key={m.id}>
                <td className="py-2 pr-3">
                  <span className="font-semibold text-steel">{m.name}</span>{" "}
                  <span className={`rounded px-1.5 py-0.5 text-[11px] font-semibold ${partyClass(m.party)}`}>{partyLabel(m.party, m.state)}</span>
                </td>
                <td className="py-2 pr-3 text-right tabular-nums">{m.trades}</td>
                <td className="py-2 pr-3 text-right tabular-nums">{compactMoney(m.volume)}</td>
                <td className="py-2 pr-3 text-right tabular-nums text-slate-500">{m.scoredBuys || "-"}</td>
                <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(m.avgExcessReturnPct ?? 0)}`}>
                  {m.avgExcessReturnPct === null ? "-" : signedPercent(m.avgExcessReturnPct, 1)}
                </td>
                <td className="whitespace-nowrap py-2 text-slate-600">{m.lastTradedOn ?? "-"}</td>
              </tr>
            ))}
          </DataTable>
        </Panel>
      ) : null}
    </div>
  );
}
