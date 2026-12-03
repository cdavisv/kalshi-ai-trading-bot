"use client";

import { useEffect } from "react";

export default function DashboardError({
  error,
  reset
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error(error);
  }, [error]);

  return (
    <section
      role="alert"
      className="rounded-[28px] border border-white/70 bg-white/85 p-6 shadow-panel backdrop-blur"
    >
      <p className="text-xs uppercase tracking-[0.35em] text-slate-400">Dashboard error</p>
      <h2 className="mt-2 break-words text-xl font-semibold text-steel">
        This page could not be loaded
      </h2>
      <p className="mt-3 break-words rounded-2xl border border-rose-100 bg-rose-50 px-4 py-3 text-sm text-rose-800">
        {error.message || "An unexpected error occurred while loading dashboard data."}
      </p>
      <p className="mt-3 text-sm text-slate-500">
        Check that the dashboard API server is running, then retry.
        {error.digest ? ` Reference: ${error.digest}` : ""}
      </p>
      <button
        type="button"
        onClick={reset}
        className="mt-4 rounded-full bg-steel px-5 py-3 text-sm font-semibold text-white transition hover:bg-signal"
      >
        Retry
      </button>
    </section>
  );
}
