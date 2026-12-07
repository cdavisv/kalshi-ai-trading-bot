import clsx from "clsx";
import Link from "next/link";
import { ReactNode } from "react";
import { MainNav } from "./nav";

export function AppFrame({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-screen bg-halo text-ink">
      <header className="sticky top-0 z-30 border-b border-slate-200/70 bg-white/85 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl flex-col gap-3 px-6 py-3 lg:flex-row lg:items-center lg:justify-between">
          <Link href="/" className="flex items-center gap-3">
            <span
              aria-hidden
              className="flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-br from-teal-600 to-emerald-700 text-lg font-bold text-white shadow-sm"
            >
              K
            </span>
            <span>
              <span className="block text-[11px] font-semibold uppercase tracking-[0.3em] text-signal">Kalshi AI Trading Bot</span>
              <span className="mt-0.5 flex flex-wrap items-center gap-2">
                <span className="text-lg font-semibold tracking-tight text-steel">Trading Dashboard</span>
                <HeaderModeBadge />
              </span>
            </span>
          </Link>
          <MainNav />
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-6 py-8">{children}</main>
    </div>
  );
}

function parseEnvBoolean(value: string | undefined): boolean | null {
  if (!value) {
    return null;
  }

  const normalized = value.trim().toLowerCase();
  if (["1", "true", "yes", "on", "enabled"].includes(normalized)) {
    return true;
  }
  if (["0", "false", "no", "off", "disabled"].includes(normalized)) {
    return false;
  }
  return null;
}

function HeaderModeBadge() {
  const live =
    parseEnvBoolean(process.env.LIVE_TRADING_ENABLED) ??
    parseEnvBoolean(process.env.NEXT_PUBLIC_LIVE_TRADING_ENABLED);
  const shadow =
    parseEnvBoolean(process.env.SHADOW_MODE_ENABLED) ??
    parseEnvBoolean(process.env.NEXT_PUBLIC_SHADOW_MODE_ENABLED);
  const paper =
    parseEnvBoolean(process.env.PAPER_TRADING_MODE) ??
    parseEnvBoolean(process.env.NEXT_PUBLIC_PAPER_TRADING_MODE) ??
    (live === true || shadow === true ? false : true);
  const label = live ? "Live default" : shadow ? "Shadow default" : paper ? "Paper mode" : "Mode unset";
  const className = live
    ? "border-red-200 bg-red-50 text-red-700"
    : shadow
      ? "border-amber-200 bg-amber-50 text-amber-700"
      : paper
        ? "border-emerald-200 bg-emerald-50 text-emerald-700"
        : "border-slate-200 bg-slate-50 text-slate-600";

  return (
    <span className={clsx("rounded-full border px-3 py-1 text-xs font-semibold", className)}>
      {label}
    </span>
  );
}

export function Panel({
  title,
  eyebrow,
  children,
  className
}: {
  title?: string;
  eyebrow?: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section
      className={clsx(
        "rounded-3xl border border-slate-200/70 bg-white/90 p-6 shadow-panel backdrop-blur",
        className
      )}
    >
      {(eyebrow || title) && (
        <div className="mb-4">
          {eyebrow ? (
            <p className="text-[11px] font-semibold uppercase tracking-[0.28em] text-signal/80">{eyebrow}</p>
          ) : null}
          {title ? (
            <h2 className="mt-1.5 break-words text-lg font-semibold tracking-tight text-steel">{title}</h2>
          ) : null}
        </div>
      )}
      {children}
    </section>
  );
}

export function StatCard({
  label,
  value,
  tone = "default",
  helpText
}: {
  label: string;
  value: string;
  tone?: "default" | "positive" | "warning" | "negative";
  helpText?: string;
}) {
  const toneClasses = {
    default: "text-steel",
    positive: "text-signal",
    warning: "text-ember",
    negative: "text-rose"
  }[tone];
  const accent = {
    default: "bg-slate-300",
    positive: "bg-emerald-500",
    warning: "bg-amber-500",
    negative: "bg-red-500"
  }[tone];

  return (
    <div className="relative overflow-hidden rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
      <span aria-hidden className={clsx("absolute inset-y-0 left-0 w-1", accent)} />
      <p className="text-[11px] font-semibold uppercase tracking-[0.2em] text-slate-500">{label}</p>
      <p className={clsx("mt-2 text-2xl font-semibold tabular-nums tracking-tight sm:text-3xl", toneClasses)}>{value}</p>
      {helpText ? <p className="mt-1.5 text-sm text-slate-500">{helpText}</p> : null}
    </div>
  );
}

export function Badge({
  children,
  tone = "neutral"
}: {
  children: ReactNode;
  tone?: "neutral" | "positive" | "warning" | "negative";
}) {
  const toneClasses = {
    neutral: "bg-slate-100 text-slate-700",
    positive: "bg-emerald-100 text-emerald-700",
    warning: "bg-amber-100 text-amber-700",
    negative: "bg-red-100 text-red-700"
  }[tone];

  return (
    <span className={clsx("inline-flex items-center whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-semibold", toneClasses)}>
      {children}
    </span>
  );
}

export function LlmTokenBadge({ children = "LLM" }: { children?: string }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-xs font-semibold text-amber-700">
      <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
      {children}
    </span>
  );
}

export function EmptyState({
  title,
  body
}: {
  title: string;
  body: string;
}) {
  return (
    <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50/70 px-6 py-10 text-center">
      <h3 className="text-lg font-semibold text-steel">{title}</h3>
      <p className="mt-2 text-sm text-slate-500">{body}</p>
    </div>
  );
}

/** Small labelled number, e.g. inside a table cell or card footer. */
export function Meter({ value, max = 100, tone = "positive" }: { value: number; max?: number; tone?: "positive" | "negative" | "neutral" }) {
  const pct = Math.max(0, Math.min(100, (Math.abs(value) / max) * 100));
  const bar = { positive: "bg-emerald-500", negative: "bg-red-500", neutral: "bg-slate-400" }[tone];
  return (
    <span className="inline-block h-1.5 w-full overflow-hidden rounded-full bg-slate-100 align-middle">
      <span className={clsx("block h-full rounded-full", bar)} style={{ width: `${pct}%` }} />
    </span>
  );
}

/** Shared table shell so every data table has the same header and row rhythm. */
export function DataTable({ head, children, minWidth = 640 }: { head: Array<{ label: string; align?: "left" | "right" }>; children: ReactNode; minWidth?: number }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" style={{ minWidth }}>
        <thead>
          <tr className="border-b border-slate-200 text-left text-[11px] uppercase tracking-[0.14em] text-slate-500">
            {head.map((column) => (
              <th key={column.label} className={clsx("pb-2 pr-3 font-semibold last:pr-0", column.align === "right" && "text-right")}>
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="[&>tr:hover]:bg-slate-50/80 [&>tr]:border-b [&>tr]:border-slate-100 [&>tr:last-child]:border-0">{children}</tbody>
      </table>
    </div>
  );
}
