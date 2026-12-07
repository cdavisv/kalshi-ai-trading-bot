"use client";

import clsx from "clsx";
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { LAYOUTS, PALETTES, useTheme, type LayoutId } from "../lib/theme";

function LayoutThumb({ id }: { id: LayoutId }) {
  const block = "fill-current opacity-25";
  const strong = "fill-current opacity-70";
  return (
    <svg aria-hidden viewBox="0 0 64 40" className="h-12 w-full text-accent">
      <rect x="0.5" y="0.5" width="63" height="39" rx="5" className="fill-none stroke-current opacity-30" />
      {id === "rail" ? (
        <>
          <rect x="4" y="4" width="13" height="32" rx="2.5" className={strong} />
          <rect x="20" y="4" width="24" height="15" rx="2.5" className={block} />
          <rect x="47" y="4" width="13" height="15" rx="2.5" className={block} />
          <rect x="20" y="22" width="12" height="14" rx="2.5" className={block} />
          <rect x="35" y="22" width="25" height="14" rx="2.5" className={block} />
        </>
      ) : null}
      {id === "top" ? (
        <>
          <rect x="4" y="4" width="56" height="6" rx="2.5" className={strong} />
          <rect x="4" y="13" width="34" height="11" rx="2.5" className={block} />
          <rect x="41" y="13" width="19" height="11" rx="2.5" className={block} />
          <rect x="4" y="27" width="17" height="9" rx="2.5" className={block} />
          <rect x="24" y="27" width="17" height="9" rx="2.5" className={block} />
          <rect x="44" y="27" width="16" height="9" rx="2.5" className={block} />
        </>
      ) : null}
      {id === "compact" ? (
        <>
          <rect x="4" y="4" width="5" height="32" rx="2" className={strong} />
          <rect x="12" y="4" width="14" height="9" rx="2" className={block} />
          <rect x="29" y="4" width="14" height="9" rx="2" className={block} />
          <rect x="46" y="4" width="14" height="9" rx="2" className={block} />
          <rect x="12" y="16" width="31" height="9" rx="2" className={block} />
          <rect x="46" y="16" width="14" height="9" rx="2" className={block} />
          <rect x="12" y="28" width="14" height="8" rx="2" className={block} />
          <rect x="29" y="28" width="31" height="8" rx="2" className={block} />
        </>
      ) : null}
    </svg>
  );
}

/** Header button plus slide-over: five palettes, three layouts, saved in this browser. */
export function CustomizePanel() {
  const [open, setOpen] = useState(false);
  // The header blurs its backdrop, which would trap a fixed drawer inside it; render on <body> instead.
  const [host, setHost] = useState<HTMLElement | null>(null);
  useEffect(() => setHost(document.body), []);
  const { palette, layout, setPalette, setLayout, reset } = useTheme();

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-3.5 py-1.5 text-sm font-medium text-slate-700 transition hover:border-accent/60 hover:text-accent"
      >
        <svg aria-hidden viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
          <path d="M4 7h10M18 7h2M4 17h2M10 17h10" />
          <circle cx="16" cy="7" r="2" />
          <circle cx="8" cy="17" r="2" />
        </svg>
        <span className="hidden sm:inline">Customize</span>
      </button>

      {host ? createPortal(
      /* The clipping wrapper keeps the off-screen drawer from widening the page. */
      <div className={clsx("fixed inset-0 z-50 overflow-hidden", !open && "pointer-events-none")}>
      <div
        aria-hidden
        onClick={() => setOpen(false)}
        className={clsx("absolute inset-0 bg-black/35 transition-opacity duration-300", open ? "opacity-100" : "opacity-0")}
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Customize dashboard"
        aria-hidden={!open}
        inert={!open}
        className={clsx(
          "absolute inset-y-0 right-0 flex w-[min(24rem,100vw)] flex-col border-l border-slate-200 bg-white shadow-2xl transition-transform duration-300 ease-out",
          open ? "translate-x-0" : "translate-x-full"
        )}
      >
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4">
          <div>
            <p className="bento-label text-accent">Customize</p>
            <h2 className="mt-1 text-lg font-semibold tracking-tight text-steel">Make it yours</h2>
            <p className="mt-1 text-sm text-slate-500">Changes apply instantly and are remembered in this browser.</p>
          </div>
          <button
            type="button"
            onClick={() => setOpen(false)}
            aria-label="Close"
            className="rounded-full border border-slate-200 p-2 text-slate-500 transition hover:border-accent/60 hover:text-accent"
          >
            <svg aria-hidden viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
        </div>

        <div className="flex-1 space-y-8 overflow-y-auto px-5 py-5">
          <section>
            <h3 className="bento-label">Palette</h3>
            <div className="mt-3 grid grid-cols-1 gap-2.5" role="radiogroup" aria-label="Palette">
              {PALETTES.map((option) => {
                const active = option.id === palette;
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => setPalette(option.id)}
                    className={clsx(
                      "flex items-center gap-3 rounded-2xl border p-2.5 text-left transition",
                      active ? "border-accent bg-accent/10 shadow-glow" : "border-slate-200 hover:border-slate-300 hover:bg-slate-50"
                    )}
                  >
                    <span
                      aria-hidden
                      className="relative flex h-12 w-20 shrink-0 items-end gap-1 overflow-hidden rounded-xl border border-black/20 p-1.5"
                      style={{ background: option.bg }}
                    >
                      <span className="h-full flex-[1.4] rounded-md" style={{ background: `linear-gradient(135deg, ${option.accent}, ${option.accent2})` }} />
                      <span className="h-3/5 flex-1 rounded-md" style={{ background: option.card, boxShadow: "inset 0 0 0 1px rgba(128,128,128,0.25)" }} />
                      <span className="h-4/5 flex-1 rounded-md" style={{ background: option.card, boxShadow: "inset 0 0 0 1px rgba(128,128,128,0.25)" }} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold text-steel">{option.name}</span>
                      <span className="block truncate text-xs text-slate-500">{option.hint}</span>
                    </span>
                    <span
                      aria-hidden
                      className={clsx("mr-1 flex h-5 w-5 items-center justify-center rounded-full border", active ? "border-accent bg-accent text-accent-ink" : "border-slate-300")}
                    >
                      {active ? (
                        <svg viewBox="0 0 24 24" className="h-3 w-3" fill="none" stroke="currentColor" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
                          <path d="M5 12.5l4.5 4.5L19 7.5" />
                        </svg>
                      ) : null}
                    </span>
                  </button>
                );
              })}
            </div>
          </section>

          <section>
            <h3 className="bento-label">Layout</h3>
            <div className="mt-3 grid grid-cols-3 gap-2.5" role="radiogroup" aria-label="Layout">
              {LAYOUTS.map((option) => {
                const active = option.id === layout;
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    title={option.hint}
                    onClick={() => setLayout(option.id)}
                    className={clsx(
                      "rounded-2xl border p-2.5 text-center transition",
                      active ? "border-accent bg-accent/10 shadow-glow" : "border-slate-200 hover:border-slate-300 hover:bg-slate-50"
                    )}
                  >
                    <LayoutThumb id={option.id} />
                    <span className="mt-2 block text-xs font-semibold text-steel">{option.name}</span>
                  </button>
                );
              })}
            </div>
            <p className="mt-3 text-xs leading-5 text-slate-500">{LAYOUTS.find((option) => option.id === layout)?.hint}.</p>
          </section>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-slate-200 px-5 py-4">
          <button type="button" onClick={reset} className="text-sm font-medium text-slate-500 transition hover:text-accent">
            Reset to default
          </button>
          <button
            type="button"
            onClick={() => setOpen(false)}
            className="rounded-full bg-accent px-5 py-2 text-sm font-semibold text-accent-ink transition hover:brightness-110"
          >
            Done
          </button>
        </div>
      </aside>
      </div>,
      host
      ) : null}
    </>
  );
}
