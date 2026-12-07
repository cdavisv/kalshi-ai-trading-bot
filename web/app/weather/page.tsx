import { AgentAutoRefresh } from "../../components/agent-auto-refresh";
import { Badge, DataTable, EmptyState, Meter, Panel, StatCard } from "../../components/ui";
import { getWeather, shortTime, type WeatherKindReport, type WeatherPayload } from "../../lib/agents";

export const dynamic = "force-dynamic";

const STATION_NAMES: Record<string, string> = {
  NY: "New York (Central Park)",
  CHI: "Chicago (Midway)",
  MIA: "Miami",
  AUS: "Austin",
  DEN: "Denver",
  LAX: "Los Angeles",
  PHIL: "Philadelphia",
  HOU: "Houston"
};

function degrees(value: number | null): string {
  return value === null ? "-" : `${value.toFixed(1)}°F`;
}

function improvement(before: number, after: number): number {
  return before > 0 ? (1 - after / before) * 100 : 0;
}

function KindCard({ report }: { report: WeatherKindReport }) {
  const label = report.kind === "high" ? "Daily high" : "Daily low";
  if (report.baselineMiss === null || report.modelMiss === null) {
    return (
      <div className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
        <p className="text-base font-semibold text-steel">{label}</p>
        <p className="mt-2 text-sm text-slate-500">Not trained: {report.reason ?? "unknown reason"}.</p>
      </div>
    );
  }
  const maxMiss = Math.max(...report.byStation.map((s) => s.baselineMiss), report.baselineMiss, 1);
  return (
    <div className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-base font-semibold text-steel">{label}</p>
        <Badge tone={report.inUse ? "positive" : "warning"}>{report.inUse ? "In use" : "Not used - did not beat the plain forecast"}</Badge>
      </div>
      <div className="mt-4 grid grid-cols-3 gap-3 text-sm">
        <div>
          <p className="text-[11px] uppercase tracking-wide text-slate-400">Plain forecast misses by</p>
          <p className="text-xl font-semibold tabular-nums text-slate-600">{degrees(report.baselineMiss)}</p>
        </div>
        <div>
          <p className="text-[11px] uppercase tracking-wide text-slate-400">With the model</p>
          <p className="text-xl font-semibold tabular-nums text-signal">{degrees(report.modelMiss)}</p>
        </div>
        <div>
          <p className="text-[11px] uppercase tracking-wide text-slate-400">Probability score</p>
          <p className={`text-xl font-semibold tabular-nums ${(report.scoreImprovementPct ?? 0) > 0 ? "text-signal" : "text-rose"}`}>
            {report.scoreImprovementPct === null ? "-" : `${report.scoreImprovementPct > 0 ? "+" : ""}${report.scoreImprovementPct.toFixed(1)}%`}
          </p>
        </div>
      </div>
      <p className="mt-3 text-xs text-slate-500">
        Measured on {report.holdoutRows.toLocaleString("en-US")} forecasts from {report.holdoutFrom} to {report.holdoutTo} that the model never saw in
        training ({report.rows.toLocaleString("en-US")} forecasts in total). Its stated uncertainty contained the real temperature{" "}
        {report.modelCoveragePct?.toFixed(0)}% of the time (68% is ideal; the old fixed error bars managed {report.baselineCoveragePct?.toFixed(0)}%).
      </p>

      <p className="mt-5 text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500">Average miss by city</p>
      <ul className="mt-2 space-y-2 text-sm">
        {report.byStation.map((s) => (
          <li key={s.station} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_auto] items-center gap-3">
            <span className="truncate text-slate-700">{STATION_NAMES[s.station] ?? s.station}</span>
            <span className="space-y-1">
              <Meter value={s.baselineMiss} max={maxMiss} tone="neutral" />
              <Meter value={s.modelMiss} max={maxMiss} tone="positive" />
            </span>
            <span className="whitespace-nowrap text-right text-xs tabular-nums text-slate-500">
              {s.baselineMiss.toFixed(1)}° to <span className="font-semibold text-signal">{s.modelMiss.toFixed(1)}°</span>
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-xs text-slate-400">Grey bar: plain forecast. Green bar: with the model. Shorter is better.</p>

      <p className="mt-5 text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500">By days ahead</p>
      <div className="mt-2 grid grid-cols-5 gap-2 text-center text-xs">
        {report.byLead.map((l) => (
          <div key={l.leadDays} className="rounded-xl bg-slate-50 px-2 py-2">
            <p className="text-slate-400">{l.leadDays} day{l.leadDays === 1 ? "" : "s"}</p>
            <p className="font-semibold tabular-nums text-steel">{l.modelMiss.toFixed(1)}°</p>
            <p className="tabular-nums text-signal">-{improvement(l.baselineMiss, l.modelMiss).toFixed(0)}%</p>
          </div>
        ))}
      </div>
    </div>
  );
}

function Unavailable({ error }: { error?: string }) {
  return (
    <Panel eyebrow="Weather" title="Weather forecasting model">
      <EmptyState
        title={error ? "Could not load the weather model" : "The weather model has not been trained yet"}
        body={error ?? "Train it from the project folder with:  python cli.py weather-ml train   (takes about a minute; the bot retrains it weekly while it runs)."}
      />
    </Panel>
  );
}

export default async function WeatherPage() {
  let data: WeatherPayload;
  try {
    data = await getWeather();
  } catch (error) {
    return <Unavailable error={error instanceof Error ? error.message : "The dashboard API is not reachable."} />;
  }
  if (!data.available) {
    return <Unavailable />;
  }
  const model = data.model;
  const stale = (model?.ageDays ?? 0) > 45;
  const inUse = model?.kinds.filter((k) => k.inUse).length ?? 0;
  const candidates = data.scan.candidates;

  return (
    <div className="space-y-6">
      <Panel>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.28em] text-signal/80">Weather - Kalshi temperature markets</p>
            <h2 className="mt-1.5 text-xl font-semibold tracking-tight text-steel">Weather forecasting model</h2>
            <p className="mt-1 max-w-3xl text-sm text-slate-600">
              A machine-learning model studies how past forecasts for each settlement station compared with the official reading, then corrects
              today&apos;s forecast and sizes its uncertainty. It is blended with the live forecast ensemble for markets one to five days out.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            {model ? <Badge tone={stale ? "warning" : inUse ? "positive" : "warning"}>{stale ? "Model too old - ignored" : inUse ? "Model active" : "Model not in use"}</Badge> : null}
            <AgentAutoRefresh seconds={120} />
          </div>
        </div>
        {model ? (
          <div className="mt-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard label="Last trained" value={model.trainedAt ? shortTime(model.trainedAt).split(",")[0] : "-"} helpText={model.ageDays !== null ? `${model.ageDays.toFixed(1)} days ago - retrains weekly` : undefined} />
            <StatCard label="History learned from" value={`${model.kinds[0]?.rows.toLocaleString("en-US") ?? 0}`} helpText={`forecasts, ${model.historyStart} to ${model.historyEnd}`} />
            <StatCard label="Stations" value={String(model.stations.length)} helpText={model.stations.join(", ")} />
            <StatCard
              label="Models in use"
              value={`${inUse} of ${model.kinds.length}`}
              tone={inUse === model.kinds.length ? "positive" : "warning"}
              helpText="Each must beat the plain forecast on unseen days"
            />
          </div>
        ) : (
          <p className="mt-4 rounded-2xl bg-amber-50 px-4 py-3 text-sm text-amber-800">
            No trained model found. Run <code>python cli.py weather-ml train</code>.
          </p>
        )}
      </Panel>

      {model ? (
        <div className="grid gap-6 xl:grid-cols-2">
          {model.kinds.map((kind) => (
            <KindCard key={kind.kind} report={kind} />
          ))}
        </div>
      ) : null}

      <Panel eyebrow="Latest scan" title={data.scan.scannedAt ? `Weather opportunities found ${shortTime(data.scan.scannedAt)}` : "Weather opportunities"}>
        {candidates.length ? (
          <DataTable
            minWidth={760}
            head={[{ label: "Market" }, { label: "Side" }, { label: "Price", align: "right" }, { label: "Model chance", align: "right" }, { label: "Edge after fees", align: "right" }, { label: "Days out", align: "right" }, { label: "Method" }]}
          >
            {candidates.map((c) => (
              <tr key={c.ticker} className="align-top">
                <td className="py-2.5 pr-3">
                  <span className="font-semibold text-steel">{c.ticker}</span>
                  <div className="max-w-[320px] truncate text-xs text-slate-500">{c.title}</div>
                </td>
                <td className="py-2.5 pr-3">
                  <Badge tone={c.side === "YES" ? "positive" : "negative"}>{c.side}</Badge>
                </td>
                <td className="py-2.5 pr-3 text-right tabular-nums">{c.price === null ? "-" : `${Math.round(c.price * 100)}c`}</td>
                <td className="py-2.5 pr-3 text-right tabular-nums">{c.modelProbability === null ? "-" : `${(c.modelProbability * 100).toFixed(0)}%`}</td>
                <td className="py-2.5 pr-3 text-right tabular-nums text-signal">{c.netEdge === null ? "-" : `+${(c.netEdge * 100).toFixed(1)}c`}</td>
                <td className="py-2.5 pr-3 text-right tabular-nums">{c.leadDays === null ? "-" : c.leadDays.toFixed(0)}</td>
                <td className="py-2.5 text-xs text-slate-500">
                  {c.method.replace(/_/g, " ")}
                  {c.usedMl ? <span className="ml-1 font-semibold text-signal">+ ML</span> : null}
                </td>
              </tr>
            ))}
          </DataTable>
        ) : (
          <EmptyState title="No scan results stored" body="Run  python cli.py weather-scan  or start the bot; it sweeps every open weather market every 30 minutes." />
        )}
      </Panel>
    </div>
  );
}
