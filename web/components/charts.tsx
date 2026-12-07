"use client";

import dynamic from "next/dynamic";
import { useChartColors } from "../lib/theme";

const ReactECharts = dynamic(() => import("echarts-for-react"), { ssr: false });

const usd = (value: number) => `$${Math.round(value).toLocaleString("en-US")}`;

export type ChartTone = "accent" | "positive" | "negative" | "warning";

/** Turns "rgb(1, 2, 3)" or "#rrggbb" into an rgba() string. */
function withAlpha(color: string, alpha: number): string {
  const rgb = color.match(/^rgb\(([^)]+)\)$/);
  if (rgb) {
    return `rgba(${rgb[1]}, ${alpha})`;
  }
  const hex = color.match(/^#([0-9a-f]{6})$/i);
  if (hex) {
    const n = parseInt(hex[1], 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
  }
  return color;
}

function Placeholder({ height }: { height: number }) {
  return <div aria-hidden className="animate-pulse rounded-2xl bg-slate-100/60" style={{ height }} />;
}

export function LineChart({
  title,
  data,
  color,
  tone = "accent",
  yAxisLabel = "Value",
  multiDay = false,
  seriesName,
  compare
}: {
  title: string;
  data: Array<{ timestamp: string; value: number }>;
  /** Explicit colour; otherwise `tone` picks one from the active palette. */
  color?: string;
  tone?: ChartTone;
  yAxisLabel?: string;
  /** Series spans days: label points with the date and fit the y-axis to the data. */
  multiDay?: boolean;
  seriesName?: string;
  /** Optional second line on the same axis (e.g. the market index), aligned to `data`. */
  compare?: { name: string; values: Array<number | null>; color?: string };
}) {
  const theme = useChartColors();
  if (!theme) {
    return <Placeholder height={320} />;
  }
  const line = color ?? theme[tone];
  const compareColor = compare?.color ?? theme.muted;
  const label = (timestamp: string) =>
    multiDay
      ? new Date(timestamp).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })
      : new Date(timestamp).toLocaleTimeString();
  const money = yAxisLabel === "USD";
  const series: Array<Record<string, unknown>> = [
    {
      name: seriesName ?? (title || yAxisLabel),
      type: "line",
      smooth: true,
      showSymbol: false,
      lineStyle: { color: line, width: 2.5, shadowColor: withAlpha(line, 0.45), shadowBlur: 12 },
      itemStyle: { color: line },
      areaStyle: {
        color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: withAlpha(line, 0.28) }, { offset: 1, color: withAlpha(line, 0) }] }
      },
      data: data.map((point) => point.value)
    }
  ];
  if (compare) {
    series.push({
      name: compare.name,
      type: "line",
      smooth: true,
      showSymbol: false,
      connectNulls: true,
      lineStyle: { color: compareColor, width: 1.75, type: "dashed" },
      itemStyle: { color: compareColor },
      data: compare.values
    });
  }
  return (
    <ReactECharts
      style={{ height: 320 }}
      notMerge
      option={{
        backgroundColor: "transparent",
        animationDuration: 900,
        title: { text: title, textStyle: { color: theme.text, fontSize: 15, fontWeight: 600 } },
        tooltip: {
          trigger: "axis",
          backgroundColor: theme.surface,
          borderColor: theme.axis,
          textStyle: { color: theme.text },
          valueFormatter: (value: unknown) => (typeof value === "number" ? (money ? usd(value) : value.toLocaleString("en-US")) : "-")
        },
        legend: compare ? { top: 0, right: 0, icon: "roundRect", itemWidth: 14, itemHeight: 4, textStyle: { color: theme.muted } } : undefined,
        grid: { left: multiDay ? 64 : 36, right: 20, top: compare || title ? 44 : 20, bottom: 36 },
        xAxis: {
          type: "category",
          data: data.map((point) => label(point.timestamp)),
          boundaryGap: false,
          axisLine: { lineStyle: { color: theme.axis } },
          axisTick: { show: false },
          axisLabel: { color: theme.muted, hideOverlap: true }
        },
        yAxis: {
          type: "value",
          scale: multiDay,
          name: compare ? undefined : yAxisLabel,
          nameTextStyle: { color: theme.muted },
          axisLine: { show: false },
          axisLabel: { color: theme.muted, formatter: money ? (value: number) => usd(value) : undefined },
          splitLine: { lineStyle: { color: theme.grid } }
        },
        series
      }}
    />
  );
}

export function CandlestickChart({
  title,
  candles
}: {
  title: string;
  candles: Array<[number, number, number, number, number]>;
}) {
  const theme = useChartColors();
  if (!theme) {
    return <Placeholder height={360} />;
  }
  return (
    <ReactECharts
      style={{ height: 360 }}
      notMerge
      option={{
        backgroundColor: "transparent",
        title: { text: title, textStyle: { color: theme.text, fontSize: 15, fontWeight: 600 } },
        tooltip: { trigger: "axis", backgroundColor: theme.surface, borderColor: theme.axis, textStyle: { color: theme.text } },
        grid: { left: 48, right: 20, top: 48, bottom: 36 },
        xAxis: {
          type: "category",
          data: candles.map((entry) => new Date(entry[0]).toLocaleTimeString()),
          boundaryGap: true,
          axisLine: { lineStyle: { color: theme.axis } },
          axisTick: { show: false },
          axisLabel: { color: theme.muted, hideOverlap: true }
        },
        yAxis: {
          scale: true,
          axisLine: { show: false },
          axisLabel: { color: theme.muted },
          splitLine: { lineStyle: { color: theme.grid } }
        },
        series: [
          {
            type: "candlestick",
            data: candles.map((entry) => [entry[1], entry[4], entry[3], entry[2]]),
            itemStyle: {
              color: theme.positive,
              color0: theme.negative,
              borderColor: theme.positive,
              borderColor0: theme.negative
            }
          }
        ]
      }}
    />
  );
}
