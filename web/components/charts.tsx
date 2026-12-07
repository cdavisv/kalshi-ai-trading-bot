"use client";

import dynamic from "next/dynamic";

const ReactECharts = dynamic(() => import("echarts-for-react"), { ssr: false });

const usd = (value: number) => `$${Math.round(value).toLocaleString("en-US")}`;

export function LineChart({
  title,
  data,
  color = "#0f766e",
  yAxisLabel = "Value",
  multiDay = false,
  seriesName,
  compare
}: {
  title: string;
  data: Array<{ timestamp: string; value: number }>;
  color?: string;
  yAxisLabel?: string;
  /** Series spans days: label points with the date and fit the y-axis to the data. */
  multiDay?: boolean;
  seriesName?: string;
  /** Optional second line on the same axis (e.g. the market index), aligned to `data`. */
  compare?: { name: string; values: Array<number | null>; color?: string };
}) {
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
      lineStyle: { color, width: 2.5 },
      itemStyle: { color },
      areaStyle: {
        color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: `${color}33` }, { offset: 1, color: `${color}05` }] }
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
      lineStyle: { color: compare.color ?? "#64748b", width: 1.75, type: "dashed" },
      itemStyle: { color: compare.color ?? "#64748b" },
      data: compare.values
    });
  }
  return (
    <ReactECharts
      style={{ height: 320 }}
      option={{
        backgroundColor: "transparent",
        title: { text: title, textStyle: { color: "#1f2937", fontSize: 16 } },
        tooltip: {
          trigger: "axis",
          valueFormatter: (value: unknown) => (typeof value === "number" ? (money ? usd(value) : value.toLocaleString("en-US")) : "-")
        },
        legend: compare ? { top: 0, right: 0, icon: "roundRect", itemWidth: 14, itemHeight: 4, textStyle: { color: "#475569" } } : undefined,
        grid: { left: multiDay ? 64 : 36, right: 20, top: compare || title ? 44 : 20, bottom: 36 },
        xAxis: {
          type: "category",
          data: data.map((point) => label(point.timestamp)),
          boundaryGap: false,
          axisLine: { lineStyle: { color: "#cbd5e1" } },
          axisLabel: { color: "#64748b", hideOverlap: true }
        },
        yAxis: {
          type: "value",
          scale: multiDay,
          name: compare ? undefined : yAxisLabel,
          axisLine: { lineStyle: { color: "#cbd5e1" } },
          axisLabel: { color: "#64748b", formatter: money ? (value: number) => usd(value) : undefined },
          splitLine: { lineStyle: { color: "#eef2f7" } }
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
  return (
    <ReactECharts
      style={{ height: 360 }}
      option={{
        backgroundColor: "transparent",
        title: { text: title, textStyle: { color: "#1f2937", fontSize: 16 } },
        tooltip: { trigger: "axis" },
        grid: { left: 36, right: 20, top: 48, bottom: 36 },
        xAxis: {
          type: "category",
          data: candles.map((entry) => new Date(entry[0]).toLocaleTimeString()),
          boundaryGap: true,
          axisLine: { lineStyle: { color: "#cbd5e1" } }
        },
        yAxis: {
          scale: true,
          axisLine: { lineStyle: { color: "#cbd5e1" } },
          splitLine: { lineStyle: { color: "#e2e8f0" } }
        },
        series: [
          {
            type: "candlestick",
            data: candles.map((entry) => [entry[1], entry[4], entry[3], entry[2]]),
            itemStyle: {
              color: "#0f766e",
              color0: "#be123c",
              borderColor: "#0f766e",
              borderColor0: "#be123c"
            }
          }
        ]
      }}
    />
  );
}
