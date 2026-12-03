import { AgentAutoRefresh } from "../../components/agent-auto-refresh";
import { LineChart } from "../../components/charts";
import { Badge, EmptyState, Panel, StatCard } from "../../components/ui";
import { describeAgent, getFollow, shortTime, signedMoney, signedPercent, type FollowPayload } from "../../lib/agents";
import { formatMoney } from "../../lib/format";

export const dynamic = "force-dynamic";

function gainClass(value: number): string {
  return value > 0 ? "text-signal" : value < 0 ? "text-rose" : "text-slate-600";
}

function decisionTone(decision: string): "positive" | "warning" | "neutral" {
  return decision === "copied" || decision === "sold" ? "positive" : decision === "skipped" ? "neutral" : "warning";
}

function NotRunning({ error }: { error?: string }) {
  return (
    <Panel eyebrow="Follow the bots" title="Bot follower">
      <EmptyState
        title={error ? "Could not load the follow account" : "The follow agent has not run yet"}
        body={error ?? "Start it from the project folder with:  python cli.py follow run   (paper money only - it never places real orders)."}
      />
    </Panel>
  );
}

export default async function FollowPage() {
  let data: FollowPayload;
  try {
    data = await getFollow();
  } catch (error) {
    return <NotRunning error={error instanceof Error ? error.message : "The dashboard API is not reachable."} />;
  }
  if (!data.available || !data.account) {
    return <NotRunning />;
  }

  const account = data.account;
  const agent = describeAgent(data.agent);
  const followed = data.accounts.filter((a) => a.followed);
  const others = data.accounts.filter((a) => !a.followed);

  return (
    <div className="space-y-6">
      <Panel>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-xs uppercase tracking-[0.35em] text-slate-400">Follow the bots - paper money</p>
            <h2 className="mt-2 text-xl font-semibold text-steel">Copying the most profitable automated traders</h2>
            <p className="mt-1 text-sm text-slate-600">
              Accounts reviewed <span className="font-semibold text-steel">{shortTime(data.lastAccountReviewAt)}</span>
              {data.reviewSummary
                ? ` - ${data.reviewSummary.reviewed} top earners checked, ${data.reviewSummary.bots} trade like bots, following ${data.reviewSummary.following}`
                : ""}
              . Their trades last checked <span className="font-semibold text-steel">{shortTime(data.lastTradeCheckAt)}</span>.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Badge tone={agent.tone}>{agent.label}</Badge>
            <AgentAutoRefresh />
          </div>
        </div>
        {data.agent.status === "stopped" || data.agent.status === "error" ? (
          <p className="mt-3 rounded-2xl bg-amber-50 px-4 py-3 text-sm text-amber-800">
            The agent last checked in at {shortTime(data.agent.lastTickAt)}, so new bot trades are not being followed. Restart it with{" "}
            <code>python cli.py follow run</code>.
          </p>
        ) : null}
        <div className="mt-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <StatCard label="Copy account value" value={formatMoney(account.equity)} helpText={`Started with ${formatMoney(account.startingCash)}`} />
          <StatCard
            label="Total gain"
            value={signedMoney(account.totalReturn, 2)}
            tone={account.totalReturn > 0 ? "positive" : account.totalReturn < 0 ? "negative" : "default"}
            helpText={signedPercent(account.totalReturnPct)}
          />
          <StatCard label="Open copies" value={String(data.positions.length)} helpText={`${formatMoney(account.positionsValue)} at current bid`} />
          <StatCard
            label="Closed copies"
            value={String(account.closedTrades)}
            helpText={account.closedTrades ? `${account.winRate.toFixed(0)}% won - ${signedMoney(account.realizedPnl, 2)}` : "None yet"}
          />
        </div>
        <p className="mt-4 text-xs text-slate-500">
          Source: Polymarket, where every account&apos;s trades and profit are public. Stock exchanges and Kalshi publish no account identities, so bots there cannot be
          ranked by what they earned. &quot;Bot&quot; is inferred from behaviour (trade rate, no sleep gap, reaction speed, repeated order sizes), not a label the venue provides.
        </p>
      </Panel>

      <Panel eyebrow="Who it follows" title={`${followed.length} bots followed, ranked by profit this month`}>
        {data.accounts.length ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[860px] text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-[0.18em] text-slate-400">
                  <th className="pb-2 pr-3 font-semibold">Account</th>
                  <th className="pb-2 pr-3 text-right font-semibold">Made this month</th>
                  <th className="pb-2 pr-3 text-right font-semibold">All time</th>
                  <th className="pb-2 pr-3 font-semibold">Bot?</th>
                  <th className="pb-2 pr-3 font-semibold">Evidence</th>
                  <th className="pb-2 pr-3 text-right font-semibold">Our copies</th>
                  <th className="pb-2 font-semibold">Reviewed</th>
                </tr>
              </thead>
              <tbody>
                {[...followed, ...others].map((a) => (
                  <tr key={a.wallet} className={`border-t border-slate-100 align-top ${a.followed ? "" : "text-slate-500"}`}>
                    <td className="py-2 pr-3">
                      <a href={a.profileUrl} target="_blank" rel="noreferrer" className="font-semibold text-steel hover:underline">
                        {a.name.length > 22 ? `${a.name.slice(0, 20)}...` : a.name}
                      </a>
                      <div className="mt-1">{a.followed ? <Badge tone="positive">Following</Badge> : <Badge>Not followed</Badge>}</div>
                    </td>
                    <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(a.pnlMonth)}`}>
                      {signedMoney(a.pnlMonth)}
                      {a.edgePct !== null ? <div className="text-xs text-slate-400">{a.edgePct.toFixed(1)}% per $ traded</div> : null}
                    </td>
                    <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(a.pnlAllTime ?? 0)}`}>{a.pnlAllTime === null ? "-" : signedMoney(a.pnlAllTime)}</td>
                    <td className="py-2 pr-3">
                      <Badge tone={a.botLabel === "bot" ? "positive" : a.botLabel === "likely bot" ? "warning" : "neutral"}>{a.botLabel}</Badge>
                      <div className="mt-1 text-xs text-slate-400">
                        score {a.botScore.toFixed(2)} - {a.style}
                      </div>
                    </td>
                    <td className="max-w-[320px] py-2 pr-3 text-xs text-slate-600">
                      {a.evidence.join("; ")}
                      <div className="mt-1 text-slate-400">{a.followReason}</div>
                    </td>
                    <td className={`py-2 pr-3 text-right tabular-nums ${gainClass(a.copiedPnl)}`}>
                      {a.copiedTrades ? `${signedMoney(a.copiedPnl, 2)} (${a.copiedTrades})` : "-"}
                    </td>
                    <td className="whitespace-nowrap py-2 text-xs">{shortTime(a.reviewedAt)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No accounts reviewed yet" body="The first review runs as soon as the agent starts." />
        )}
      </Panel>

      <div className="grid gap-6 xl:grid-cols-[3fr_2fr]">
        <Panel eyebrow="Trade review log" title="Every followed trade, when it was seen, and what we did">
          {data.signals.length ? (
            <ul className="max-h-[520px] space-y-3 overflow-y-auto pr-1 text-sm">
              {data.signals.map((s) => (
                <li key={s.id} className="border-b border-slate-100 pb-3 last:border-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={decisionTone(s.decision)}>{s.decision}</Badge>
                    <span className="text-xs text-slate-400">
                      seen {shortTime(s.seenAt)} - bot traded {shortTime(s.tradedAt)}
                    </span>
                  </div>
                  <p className="mt-1 text-slate-700">
                    <span className="font-semibold">{s.account.length > 22 ? `${s.account.slice(0, 20)}...` : s.account}</span>{" "}
                    {s.side === "BUY" ? "bought" : "sold"} {formatMoney(s.usd)} of &quot;{s.outcome}&quot; in {s.title} at {s.price.toFixed(3)}
                  </p>
                  <p className="text-slate-500">{s.reason}</p>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="No trades seen yet" body="Trades by followed bots appear here within a minute of being made." />
          )}
        </Panel>

        <div className="space-y-6">
          <Panel eyebrow="Open copies" title="What we hold because a bot bought it">
            {data.positions.length ? (
              <ul className="space-y-3 text-sm">
                {data.positions.map((p) => (
                  <li key={p.tokenId} className="flex items-start justify-between gap-3 border-b border-slate-100 pb-3 last:border-0">
                    <div>
                      <span className="font-semibold text-steel">{p.outcome}</span> <span className="text-slate-600">in {p.title}</span>
                      <div className="text-xs text-slate-400">
                        following {p.followedAccount.length > 22 ? `${p.followedAccount.slice(0, 20)}...` : p.followedAccount} - bought {shortTime(p.openedAt)} at{" "}
                        {p.avgPrice.toFixed(3)}
                        {p.theirPrice !== null ? ` (bot paid ${p.theirPrice.toFixed(3)})` : ""} - priced {shortTime(p.markedAt)}
                      </div>
                    </div>
                    <div className={`whitespace-nowrap text-right tabular-nums ${gainClass(p.unrealizedPnl)}`}>
                      {signedMoney(p.unrealizedPnl, 2)}
                      <div className="text-xs text-slate-400">{formatMoney(p.marketValue)}</div>
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState title="Nothing copied right now" body="A position opens when a followed bot makes a large enough buy at a price we can still get." />
            )}
          </Panel>
          {data.equityCurve.length > 1 ? (
            <Panel eyebrow="Performance" title="Copy account value">
              <LineChart title="" multiDay data={data.equityCurve} yAxisLabel="USD" />
            </Panel>
          ) : null}
          {data.closedTrades.length ? (
            <Panel eyebrow="History" title="Closed copies">
              <ul className="max-h-[300px] space-y-2 overflow-y-auto pr-1 text-sm">
                {data.closedTrades.map((t) => (
                  <li key={t.id} className="flex items-start justify-between gap-3 border-b border-slate-100 pb-2 last:border-0">
                    <div>
                      <span className="font-semibold text-steel">{t.outcome}</span> <span className="text-slate-600">in {t.title}</span>
                      <div className="text-xs text-slate-400">
                        {t.reason} - {shortTime(t.closedAt)}
                      </div>
                    </div>
                    <div className={`whitespace-nowrap tabular-nums ${gainClass(t.pnl)}`}>{signedMoney(t.pnl, 2)}</div>
                  </li>
                ))}
              </ul>
            </Panel>
          ) : null}
        </div>
      </div>
    </div>
  );
}
