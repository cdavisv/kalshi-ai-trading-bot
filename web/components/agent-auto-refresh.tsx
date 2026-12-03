"use client";

import { useEffect, useState, useTransition } from "react";
import { useRouter } from "next/navigation";

/** Re-fetches the server-rendered page on an interval while the tab is visible. */
export function AgentAutoRefresh({ seconds = 30 }: { seconds?: number }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const [updatedAt, setUpdatedAt] = useState<string | null>(null);

  useEffect(() => {
    setUpdatedAt(new Date().toLocaleTimeString());
    const timer = window.setInterval(() => {
      if (document.visibilityState !== "visible") {
        return;
      }
      startTransition(() => {
        router.refresh();
        setUpdatedAt(new Date().toLocaleTimeString());
      });
    }, seconds * 1000);
    return () => window.clearInterval(timer);
  }, [router, seconds]);

  return (
    <button
      type="button"
      onClick={() =>
        startTransition(() => {
          router.refresh();
          setUpdatedAt(new Date().toLocaleTimeString());
        })
      }
      className="rounded-full border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-600 transition hover:border-signal hover:text-signal"
    >
      {pending ? "Refreshing..." : `Refresh${updatedAt ? ` (updated ${updatedAt})` : ""}`}
    </button>
  );
}
