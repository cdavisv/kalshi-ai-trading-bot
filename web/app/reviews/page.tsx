import { AgentAutoRefresh } from "../../components/agent-auto-refresh";
import { Badge, EmptyState, Panel, StatCard } from "../../components/ui";
import { getReviews, shortTime, type ReviewsPayload } from "../../lib/agents";

export const dynamic = "force-dynamic";

type Review = ReviewsPayload["reviews"][number];
type Verdict = Review["verdicts"][number];
type Tone = "neutral" | "positive" | "warning" | "negative";

const CONSENSUS: Record<Review["consensus"], { label: string; tone: Tone }> = {
  verified: { label: "Both agree", tone: "positive" },
  flagged: { label: "Flagged", tone: "negative" },
  mixed: { label: "Reviewer unsure", tone: "warning" },
  partial: { label: "One reviewer agrees", tone: "neutral" },
  pending: { label: "No answer yet", tone: "neutral" }
};

function verdictTone(verdict: Verdict): Tone {
  if (verdict.error || !verdict.verdict) {
    return "neutral";
  }
  return verdict.verdict === "agree" ? "positive" : verdict.verdict === "disagree" ? "negative" : "warning";
}

function reviewerName(reviewer: string): string {
  return reviewer === "claude" ? "Claude" : reviewer === "chatgpt" ? "ChatGPT" : reviewer;
}

function VerdictCard({ verdict }: { verdict: Verdict }) {
  return (
    <div className="rounded-2xl border border-slate-100 bg-slate-50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold text-steel">{reviewerName(verdict.reviewer)}</p>
        <Badge tone={verdictTone(verdict)}>
          {verdict.error || !verdict.verdict
            ? "No answer"
            : `${verdict.verdict === "agree" ? "Agrees" : verdict.verdict === "disagree" ? "Disagrees" : "Unsure"}${
                verdict.confidence === null ? "" : ` - ${(verdict.confidence * 100).toFixed(0)}% sure`
              }`}
        </Badge>
      </div>
      <p className="mt-2 text-sm leading-6 text-slate-600">{verdict.error ?? verdict.summary}</p>
      {verdict.concerns.length ? (
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-600">
          {verdict.concerns.map((concern) => (
            <li key={concern}>{concern}</li>
          ))}
        </ul>
      ) : null}
      {verdict.error ? null : <p className="mt-2 text-xs text-slate-400">{verdict.model}</p>}
    </div>
  );
}

function Unavailable({ error }: { error?: string }) {
  return (
    <Panel eyebrow="AI review" title="Second opinions on paper trades">
      <EmptyState
        title={error ? "Could not load reviews" : "No reviews yet"}
        body={error ?? "Run this from the project folder to have Claude and ChatGPT review recent paper trades:  python cli.py review run"}
      />
    </Panel>
  );
}

export default async function ReviewsPage() {
  let data: ReviewsPayload;
  try {
    data = await getReviews();
  } catch (error) {
    return <Unavailable error={error instanceof Error ? error.message : "The dashboard API is not reachable."} />;
  }
  if (!data.available) {
    return <Unavailable />;
  }

  const answered = data.counts.verified + data.counts.flagged + data.counts.mixed + data.counts.partial;

  return (
    <div className="space-y-6">
      <Panel>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-xs uppercase tracking-[0.35em] text-slate-400">AI review - advisory only</p>
            <h2 className="mt-2 text-xl font-semibold text-steel">Claude and ChatGPT check each paper trade</h2>
            <p className="mt-1 max-w-3xl text-sm leading-6 text-slate-600">
              After an agent trades, each reviewer is given the trade, the agent&apos;s reason and its model&apos;s numbers, and says whether the decision holds up. Reviews never
              place or cancel a trade. A reviewer that is not set up or fails is shown as no answer and is never counted as agreement.
            </p>
          </div>
          <AgentAutoRefresh seconds={30} />
        </div>
        <div className="mt-5 grid gap-3 sm:grid-cols-2">
          {data.providers.map((provider) => (
            <div key={provider.reviewer} className="flex items-start justify-between gap-3 rounded-2xl border border-slate-100 bg-slate-50 p-4">
              <div className="min-w-0">
                <p className="text-sm font-semibold text-steel">{provider.label}</p>
                <p className="mt-0.5 truncate text-xs text-slate-500">{provider.setup ?? provider.model}</p>
              </div>
              <Badge tone={provider.configured ? "positive" : "warning"}>{provider.configured ? "Ready" : "Not set up"}</Badge>
            </div>
          ))}
        </div>
        <p className="mt-4 text-sm leading-6 text-slate-600">
          {data.auto?.enabled
            ? `Automatic reviews are on: while the bot runs, up to ${data.auto.limit} new trades are reviewed every ${data.auto.intervalMinutes} minutes.`
            : "Automatic reviews are off. Reviews run when you start them with  python cli.py review run , or set REVIEW_AUTO_ENABLED=true in .env to have the bot run them."}
        </p>
      </Panel>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard label="Both agree" value={String(data.counts.verified)} tone={data.counts.verified ? "positive" : "default"} helpText="Every reviewer answered and agreed" />
        <StatCard label="Flagged" value={String(data.counts.flagged)} tone={data.counts.flagged ? "negative" : "default"} helpText="At least one reviewer disagreed" />
        <StatCard label="Unsure or one reviewer" value={String(data.counts.mixed + data.counts.partial)} tone={data.counts.mixed ? "warning" : "default"} helpText="Not enough for a clear verdict" />
        <StatCard label="Waiting for an answer" value={String(data.counts.pending)} helpText={data.lastRunAt ? `Last review run ${shortTime(data.lastRunAt)}` : "No review run yet"} />
      </div>

      <Panel eyebrow="Coverage" title="Every trade type, the model behind it, and how its reviews went">
        {data.kinds.length ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-[0.18em] text-slate-400">
                  <th className="pb-2 pr-3 font-semibold">Trade type</th>
                  <th className="pb-2 pr-3 font-semibold">Model that produces the numbers</th>
                  <th className="pb-2 pr-3 text-right font-semibold">Reviewed</th>
                  <th className="pb-2 text-right font-semibold">Flagged</th>
                </tr>
              </thead>
              <tbody>
                {data.kinds.map((kind) => (
                  <tr key={kind.kind} className="border-t border-slate-100">
                    <td className="py-2 pr-3 font-semibold text-steel">{kind.label}</td>
                    <td className="py-2 pr-3 text-slate-600">{kind.model}</td>
                    <td className="py-2 pr-3 text-right tabular-nums">{kind.reviewed}</td>
                    <td className={`py-2 text-right tabular-nums ${kind.flagged ? "text-rose" : ""}`}>{kind.flagged}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="Nothing to show yet" body="Trade types appear after the first review run." />
        )}
      </Panel>

      <Panel eyebrow="Reviews" title={answered ? "Latest second opinions" : "Trades sent for review"}>
        {data.reviews.length ? (
          <ul className="space-y-4">
            {data.reviews.map((review) => (
              <li key={review.ref} className="rounded-3xl border border-slate-100 p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-xs uppercase tracking-[0.2em] text-slate-400">
                      {review.kindLabel} - {shortTime(review.decidedAt)}
                    </p>
                    <p className="mt-1 font-semibold text-steel">{review.title}</p>
                    <p className="mt-1 text-sm text-slate-600">{review.action}</p>
                  </div>
                  <Badge tone={CONSENSUS[review.consensus].tone}>{CONSENSUS[review.consensus].label}</Badge>
                </div>
                <div className="mt-3 grid gap-3 md:grid-cols-2">
                  {review.verdicts.map((verdict) => (
                    <VerdictCard key={verdict.reviewer} verdict={verdict} />
                  ))}
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState title="No trades reviewed yet" body="Run  python cli.py review run  to send recent paper trades to the reviewers." />
        )}
      </Panel>
    </div>
  );
}
