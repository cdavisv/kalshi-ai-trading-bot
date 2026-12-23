"use client";

import Link from "next/link";
import { ReactNode, useEffect, useState } from "react";
import { CustomizePanel } from "./customize-panel";
import { SideNav, TopNav, usePageTitle } from "./nav";

function LiveClock() {
  const [now, setNow] = useState<string | null>(null);
  useEffect(() => {
    const tick = () => setNow(new Date().toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", second: "2-digit" }));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, []);
  return (
    <span className="hidden items-center gap-2 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium tabular-nums text-slate-600 md:inline-flex md:lay-top:hidden 2xl:lay-top:inline-flex">
      <span className="live-dot bg-emerald-500" />
      <span className="uppercase tracking-[0.18em] text-slate-500">Live</span>
      <span suppressHydrationWarning className="min-w-[5.5rem] text-right">{now ?? "--:--:--"}</span>
    </span>
  );
}

function Brand({ compactable = false }: { compactable?: boolean }) {
  return (
    <Link href="/" className="flex items-center gap-3">
      <span aria-hidden className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-hero text-base font-bold text-accent-ink shadow-glow">
        T
      </span>
      <span className={compactable ? "min-w-0 lay-compact:hidden" : "min-w-0"}>
        <span className="block text-[10px] font-semibold uppercase tracking-[0.28em] text-accent">Kalshi + Stocks</span>
        <span className="block truncate text-sm font-semibold tracking-tight text-steel">Trading Desk</span>
      </span>
    </Link>
  );
}

/**
 * App chrome. Both the rail and the top nav are always in the DOM and CSS picks one
 * from <html data-layout>, so the saved layout shows on first paint without a flash.
 */
export function Shell({ children, modeBadge }: { children: ReactNode; modeBadge: ReactNode }) {
  const title = usePageTitle();
  return (
    <div className="min-h-screen">
      <aside className="fixed inset-y-0 left-0 z-40 hidden w-60 flex-col border-r border-slate-200/70 bg-white/80 backdrop-blur-xl lay-compact:w-[4.5rem] lg:lay-compact:flex lg:lay-rail:flex">
        <div className="flex h-16 items-center border-b border-slate-200/70 px-4 lay-compact:justify-center lay-compact:px-0">
          <Brand compactable />
        </div>
        <SideNav />
        <div className="border-t border-slate-200/70 p-4 text-[11px] leading-5 text-slate-500 lay-compact:hidden">
          Paper trading only. Nothing here places real orders unless live mode is switched on.
        </div>
      </aside>

      <div className="lg:lay-compact:pl-[4.5rem] lg:lay-rail:pl-60">
        <header className="sticky top-0 z-30 border-b border-slate-200/70 bg-canvas/75 backdrop-blur-xl">
          <div className="flex h-16 items-center gap-4 px-4 sm:px-6">
            <div className="lg:lay-compact:hidden lg:lay-rail:hidden">
              <Brand />
            </div>
            <div className="hidden min-w-0 lg:lay-compact:block lg:lay-rail:block">
              <p className="text-[10px] font-semibold uppercase tracking-[0.28em] text-slate-500">Dashboard</p>
              <h1 className="truncate text-lg font-semibold tracking-tight text-steel">{title}</h1>
            </div>
            <TopNav className="hidden min-w-0 flex-1 lg:lay-top:flex" />
            <div className="ml-auto flex shrink-0 items-center gap-2">
              <LiveClock />
              {modeBadge}
              <CustomizePanel />
            </div>
          </div>
          <TopNav className="flex border-t border-slate-200/70 px-4 py-2 sm:px-6 lg:hidden" />
        </header>
        <main className="mx-auto w-full max-w-[1600px] px-4 py-6 sm:px-6 lg:py-8 lay-top:max-w-[1440px]">{children}</main>
      </div>
    </div>
  );
}
