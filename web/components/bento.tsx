"use client";

import clsx from "clsx";
import { useEffect, useId, useRef, useState } from "react";

/** Flips to true one frame after mount so CSS transitions animate from their empty state. */
function useMounted(): boolean {
  const [mounted, setMounted] = useState(false);
  useEffect(() => {
    const frame = window.requestAnimationFrame(() => setMounted(true));
    return () => window.cancelAnimationFrame(frame);
  }, []);
  return mounted;
}

/** Number that rolls to its new value whenever the live data changes. */
export function CountUp({
  value,
  decimals = 0,
  prefix = "",
  suffix = "",
  signed = false,
  className
}: {
  value: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  signed?: boolean;
  className?: string;
}) {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  const first = useRef(true);

  useEffect(() => {
    const start = first.current ? value * 0.94 : from.current;
    first.current = false;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches || start === value) {
      from.current = value;
      setShown(value);
      return;
    }
    const began = performance.now();
    const duration = 900;
    let frame = 0;
    const step = (now: number) => {
      const t = Math.min(1, (now - began) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      const current = start + (value - start) * eased;
      from.current = current;
      setShown(current);
      if (t < 1) {
        frame = window.requestAnimationFrame(step);
      }
    };
    frame = window.requestAnimationFrame(step);
    return () => window.cancelAnimationFrame(frame);
  }, [value]);

  const abs = Math.abs(shown).toLocaleString("en-US", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  const sign = shown < 0 ? "-" : signed ? "+" : "";
  return (
    <span className={clsx("tabular-nums", className)} suppressHydrationWarning>
      {sign}
      {prefix}
      {abs}
      {suffix}
    </span>
  );
}

/** Area sparkline that draws itself in. Colour comes from `currentColor`. */
export function Sparkline({ values, className, height = 64 }: { values: number[]; className?: string; height?: number }) {
  const id = useId();
  if (values.length < 2) {
    return <div className={clsx("flex items-center text-xs opacity-60", className)} style={{ height }}>Not enough history yet</div>;
  }
  const width = 320;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const points = values.map((value, index) => {
    const x = (index / (values.length - 1)) * width;
    const y = height - 4 - ((value - min) / span) * (height - 8);
    return [x, y] as const;
  });
  const line = points.map(([x, y], index) => `${index === 0 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`).join(" ");
  return (
    <svg aria-hidden viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" className={clsx("w-full", className)} style={{ height }}>
      <defs>
        <linearGradient id={`${id}-fill`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="currentColor" stopOpacity="0.35" />
          <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${line} L${width} ${height} L0 ${height} Z`} fill={`url(#${id}-fill)`} className="animate-rise-in" />
      <path d={line} fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke" pathLength={1} className="spark-draw" />
    </svg>
  );
}

/** 240-degree gauge with a gradient sweep. `value` is 0-100. */
export function RadialGauge({ value, label, caption }: { value: number; label: string; caption?: string }) {
  const id = useId();
  const mounted = useMounted();
  const pct = Math.max(0, Math.min(100, value));
  const radius = 52;
  const circumference = 2 * Math.PI * radius;
  const arc = circumference * (240 / 360);
  const filled = mounted ? (arc * pct) / 100 : 0;
  return (
    <div className="flex flex-col items-center">
      <div className="relative">
        <svg viewBox="0 0 140 140" className="h-40 w-40" role="img" aria-label={`${label}: ${pct.toFixed(0)} percent`}>
          <defs>
            <linearGradient id={`${id}-sweep`} x1="0" y1="1" x2="1" y2="0">
              <stop offset="0%" stopColor="rgb(var(--accent2))" />
              <stop offset="100%" stopColor="rgb(var(--accent))" />
            </linearGradient>
          </defs>
          <g transform="rotate(150 70 70)" fill="none" strokeWidth="11" strokeLinecap="round">
            <circle cx="70" cy="70" r={radius} stroke="rgb(var(--n200))" strokeDasharray={`${arc} ${circumference}`} />
            <circle
              cx="70"
              cy="70"
              r={radius}
              stroke={`url(#${id}-sweep)`}
              strokeDasharray={`${filled} ${circumference}`}
              style={{ transition: "stroke-dasharray 1.2s cubic-bezier(0.2, 0.7, 0.2, 1)", filter: "drop-shadow(0 0 6px rgb(var(--accent) / 0.55))" }}
            />
          </g>
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <CountUp value={pct} suffix="%" className="text-3xl font-semibold tracking-tight text-steel" />
          <span className="mt-0.5 text-[10px] font-semibold uppercase tracking-[0.2em] text-slate-500">{label}</span>
        </div>
      </div>
      {caption ? <p className="mt-1 text-center text-xs leading-5 text-slate-500">{caption}</p> : null}
    </div>
  );
}

export const SERIES_COLORS = [
  "rgb(var(--accent))",
  "rgb(var(--accent2))",
  "rgb(var(--pos))",
  "rgb(var(--warn))",
  "rgb(var(--neg-text))",
  "rgb(var(--n400))"
];

export type MixSlice = { label: string; value: number; display: string };

/** Donut with a legend. Slices keep their order; the legend carries labels and values. */
export function Donut({ slices, centerLabel, centerValue }: { slices: MixSlice[]; centerLabel: string; centerValue: string }) {
  const mounted = useMounted();
  const total = slices.reduce((sum, slice) => sum + Math.max(0, slice.value), 0);
  let offset = 0;
  return (
    <div className="flex w-full min-w-0 flex-col items-center gap-5 sm:flex-row">
      <div className="relative shrink-0">
        <svg viewBox="0 0 42 42" className="h-32 w-32 -rotate-90" role="img" aria-label={`${centerLabel} breakdown`}>
          <circle cx="21" cy="21" r="15.915" fill="none" stroke="rgb(var(--n200))" strokeWidth="5" />
          {total > 0
            ? slices.map((slice, index) => {
                const share = (Math.max(0, slice.value) / total) * 100;
                const dash = Math.max(0, share - 0.8);
                const node = (
                  <circle
                    key={slice.label}
                    cx="21"
                    cy="21"
                    r="15.915"
                    fill="none"
                    stroke={SERIES_COLORS[index % SERIES_COLORS.length]}
                    strokeWidth="5"
                    strokeDasharray={`${mounted ? dash : 0} ${100 - (mounted ? dash : 0)}`}
                    strokeDashoffset={-offset}
                    style={{ transition: `stroke-dasharray 1s cubic-bezier(0.2, 0.7, 0.2, 1) ${index * 90}ms` }}
                  />
                );
                offset += share;
                return node;
              })
            : null}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className="text-lg font-semibold tabular-nums tracking-tight text-steel">{centerValue}</span>
          <span className="text-[10px] font-semibold uppercase tracking-[0.2em] text-slate-500">{centerLabel}</span>
        </div>
      </div>
      <ul className="w-full min-w-0 space-y-2 text-sm">
        {slices.map((slice, index) => (
          <li key={slice.label} className="flex items-center gap-2.5">
            <span aria-hidden className="h-2.5 w-2.5 shrink-0 rounded-[3px]" style={{ background: SERIES_COLORS[index % SERIES_COLORS.length] }} />
            <span className="min-w-0 flex-1 truncate text-slate-600">{slice.label}</span>
            <span className="tabular-nums text-slate-500">{total > 0 ? `${((Math.max(0, slice.value) / total) * 100).toFixed(0)}%` : "-"}</span>
            <span className="w-14 shrink-0 text-right font-medium tabular-nums text-steel">{slice.display}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export type BarRow = { label: string; value: number | null; display: string; note?: string };

/** Horizontal bars on a shared 0-`max` scale; rows with no value show an empty track. */
export function BarList({ rows, max = 100, marker }: { rows: BarRow[]; max?: number; marker?: { at: number; label: string } }) {
  const mounted = useMounted();
  return (
    <ul className="space-y-3.5">
      {rows.map((row, index) => {
        const pct = row.value === null ? 0 : Math.max(0, Math.min(100, (row.value / max) * 100));
        return (
          <li key={row.label}>
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className="min-w-0 truncate font-medium text-slate-700">{row.label}</span>
              <span className="shrink-0 tabular-nums text-steel">
                {row.display}
                {row.note ? <span className="ml-2 text-xs text-slate-500">{row.note}</span> : null}
              </span>
            </div>
            <div className="relative mt-1.5 h-2 rounded-full bg-slate-100">
              <div
                className="h-full rounded-full bg-gradient-to-r from-accent2 to-accent"
                style={{ width: mounted ? `${pct}%` : "0%", transition: `width 1s cubic-bezier(0.2, 0.7, 0.2, 1) ${index * 80}ms` }}
              />
              {marker ? <span aria-hidden className="absolute -top-1 h-4 w-px bg-slate-400" style={{ left: `${(marker.at / max) * 100}%` }} /> : null}
            </div>
          </li>
        );
      })}
      {marker ? <li className="text-[11px] text-slate-500">Tick marks {marker.label}.</li> : null}
    </ul>
  );
}
