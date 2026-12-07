"use client";

import { useCallback, useSyncExternalStore } from "react";

import { DEFAULT_LAYOUT, DEFAULT_PALETTE, THEME_STORAGE_KEY, type LayoutId, type PaletteId } from "./theme-boot";

export type { LayoutId, PaletteId };
const THEME_EVENT = "dashboard-theme-change";

/** Swatches are literal colours so each card previews its palette whatever is active. */
export const PALETTES: Array<{ id: PaletteId; name: string; hint: string; bg: string; card: string; accent: string; accent2: string }> = [
  { id: "ice", name: "Ice", hint: "Graphite with ice blue", bg: "#090c11", card: "#13171e", accent: "#7dd3fc", accent2: "#6387ff" },
  { id: "aurora", name: "Aurora", hint: "Deep green with mint", bg: "#070d0c", card: "#101817", accent: "#5eead4", accent2: "#22c5eb" },
  { id: "ember", name: "Ember", hint: "Warm charcoal with amber", bg: "#0e0b09", card: "#191512", accent: "#fbbf24", accent2: "#f97316" },
  { id: "orchid", name: "Orchid", hint: "Midnight with violet", bg: "#0c0a13", card: "#161321", accent: "#c4b5fd", accent2: "#f472b6" },
  { id: "daylight", name: "Daylight", hint: "Light, for bright rooms", bg: "#f1f5fa", card: "#ffffff", accent: "#0369a1", accent2: "#0d9488" }
];

export const LAYOUTS: Array<{ id: LayoutId; name: string; hint: string }> = [
  { id: "rail", name: "Sidebar", hint: "Navigation rail on the left, bento grid beside it" },
  { id: "top", name: "Top bar", hint: "Navigation across the top, full-width content" },
  { id: "compact", name: "Compact", hint: "Icon rail and denser cards - more on one screen" }
];

const isPalette = (value: unknown): value is PaletteId => PALETTES.some((palette) => palette.id === value);
const isLayout = (value: unknown): value is LayoutId => LAYOUTS.some((layout) => layout.id === value);

function readSnapshot(): string {
  const { palette, layout } = document.documentElement.dataset;
  return `${isPalette(palette) ? palette : DEFAULT_PALETTE}|${isLayout(layout) ? layout : DEFAULT_LAYOUT}`;
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(THEME_EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(THEME_EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

function apply(palette: PaletteId, layout: LayoutId) {
  const root = document.documentElement;
  root.dataset.palette = palette;
  root.dataset.layout = layout;
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, JSON.stringify({ palette, layout }));
  } catch {
    // Private browsing: the choice still applies for this page view.
  }
  window.dispatchEvent(new Event(THEME_EVENT));
}

/** Current palette and layout, kept on <html data-palette data-layout> so CSS does the work. */
export function useTheme() {
  const snapshot = useSyncExternalStore(subscribe, readSnapshot, () => `${DEFAULT_PALETTE}|${DEFAULT_LAYOUT}`);
  const [palette, layout] = snapshot.split("|") as [PaletteId, LayoutId];
  const setPalette = useCallback((next: PaletteId) => apply(next, readSnapshot().split("|")[1] as LayoutId), []);
  const setLayout = useCallback((next: LayoutId) => apply(readSnapshot().split("|")[0] as PaletteId, next), []);
  const reset = useCallback(() => apply(DEFAULT_PALETTE, DEFAULT_LAYOUT), []);
  return { palette, layout, setPalette, setLayout, reset };
}

export type ChartColors = {
  text: string;
  muted: string;
  axis: string;
  grid: string;
  surface: string;
  accent: string;
  positive: string;
  negative: string;
  warning: string;
  rgba: (name: "accent" | "pos" | "neg" | "warn", alpha: number) => string;
};

/** Resolved colours for canvas charts, which cannot read CSS variables themselves. */
export function useChartColors(): ChartColors | null {
  const snapshot = useSyncExternalStore(subscribe, readSnapshot, () => "");
  if (!snapshot || typeof window === "undefined") {
    return null;
  }
  const style = getComputedStyle(document.documentElement);
  const channels = (name: string) => style.getPropertyValue(`--${name}`).trim().split(/\s+/).join(", ");
  const rgb = (name: string) => `rgb(${channels(name)})`;
  return {
    text: rgb("text"),
    muted: rgb("n500"),
    axis: rgb("n300"),
    grid: rgb("n100"),
    surface: rgb("surface"),
    accent: rgb("accent"),
    positive: rgb("pos"),
    negative: rgb("neg"),
    warning: rgb("warn"),
    rgba: (name, alpha) => `rgba(${channels(name)}, ${alpha})`
  };
}
