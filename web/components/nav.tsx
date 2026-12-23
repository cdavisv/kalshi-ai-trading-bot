"use client";

import clsx from "clsx";
import Link from "next/link";
import { usePathname } from "next/navigation";

type NavLink = { href: string; label: string; icon: string };
type NavGroup = { label: string; links: NavLink[] };

/** `icon` is a 24x24 stroke path. */
export const NAV_GROUPS: NavGroup[] = [
  {
    label: "Desk",
    links: [
      { href: "/", label: "Overview", icon: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z" },
      { href: "/reviews", label: "AI Review", icon: "M4 5h11v8H8l-4 3zM10 16h7l3 3v-9h-2" }
    ]
  },
  {
    label: "Kalshi",
    links: [
      { href: "/live-trade", label: "Live Trade", icon: "M3 12h4l3-8 4 16 3-8h4" },
      { href: "/quick-flip", label: "Quick Flip", icon: "M13 2 4 14h7l-1 8 9-12h-7z" },
      { href: "/weather", label: "Weather", icon: "M7 18a4 4 0 0 1-.5-7.97A6 6 0 0 1 18 9.5a4.25 4.25 0 0 1-.5 8.5z" },
      { href: "/markets", label: "Markets", icon: "M5 20V10M12 20V4M19 20v-7" },
      { href: "/portfolio", label: "Portfolio", icon: "M4 8h16v11H4zM9 8V5h6v3" },
      { href: "/safety", label: "Safety", icon: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z" },
      { href: "/analysis", label: "Analysis", icon: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4" }
    ]
  },
  {
    label: "Stocks",
    links: [
      { href: "/stocks", label: "Stock Agent", icon: "M3 17l6-6 4 4 8-8M15 7h6v6" },
      { href: "/politicians", label: "Politicians", icon: "M3 21h18M5 21V10M9.5 21V10M14.5 21V10M19 21V10M12 3l9 5H3z" },
      { href: "/follow", label: "Follow Bots", icon: "M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM2 21a7 7 0 0 1 14 0M17 4a4 4 0 0 1 0 7M22 21a7 7 0 0 0-4-6" }
    ]
  }
];

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

function Icon({ path }: { path: string }) {
  return (
    <svg aria-hidden viewBox="0 0 24 24" className="h-[18px] w-[18px] shrink-0" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d={path} />
    </svg>
  );
}

/** Vertical rail. In the compact layout labels collapse to icons (with native tooltips). */
export function SideNav() {
  const pathname = usePathname() ?? "/";
  return (
    <nav aria-label="Main" className="flex flex-1 flex-col gap-6 overflow-y-auto px-3 py-4">
      {NAV_GROUPS.map((group) => (
        <div key={group.label}>
          <p className="px-3 text-[10px] font-semibold uppercase tracking-[0.28em] text-slate-400 lay-compact:px-0 lay-compact:text-center lay-compact:tracking-[0.12em]">
            {group.label}
          </p>
          <ul className="mt-2 space-y-1">
            {group.links.map((link) => {
              const active = isActive(pathname, link.href);
              return (
                <li key={link.href}>
                  <Link
                    href={link.href}
                    title={link.label}
                    aria-current={active ? "page" : undefined}
                    className={clsx(
                      "group relative flex items-center gap-3 rounded-xl px-3 py-2 text-sm font-medium transition lay-compact:justify-center lay-compact:px-0",
                      active
                        ? "bg-accent/15 text-accent shadow-[inset_0_0_0_1px_rgb(var(--accent)/0.28)]"
                        : "text-slate-600 hover:bg-slate-100 hover:text-steel"
                    )}
                  >
                    {active ? <span aria-hidden className="absolute -left-3 top-1/2 h-5 w-1 -translate-y-1/2 rounded-r-full bg-accent" /> : null}
                    <Icon path={link.icon} />
                    <span className="truncate lay-compact:sr-only">{link.label}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </nav>
  );
}

/** Horizontal pills: the top-bar layout, and every layout on small screens. */
export function TopNav({ className }: { className?: string }) {
  const pathname = usePathname() ?? "/";
  return (
    <nav aria-label="Main" className={clsx("items-center gap-1 overflow-x-auto [scrollbar-width:none]", className)}>
      {NAV_GROUPS.map((group, index) => (
        <div key={group.label} className="flex items-center gap-0.5">
          {index > 0 ? <span aria-hidden className="mx-2 h-5 w-px shrink-0 bg-slate-200" /> : null}
          {group.links.map((link) => {
            const active = isActive(pathname, link.href);
            return (
              <Link
                key={link.href}
                href={link.href}
                aria-current={active ? "page" : undefined}
                className={clsx(
                  "whitespace-nowrap rounded-full px-2.5 py-1.5 text-[13px] font-medium transition",
                  active ? "bg-accent/15 text-accent shadow-[inset_0_0_0_1px_rgb(var(--accent)/0.28)]" : "text-slate-600 hover:bg-slate-100 hover:text-steel"
                )}
              >
                {link.label}
              </Link>
            );
          })}
        </div>
      ))}
    </nav>
  );
}

export function usePageTitle(): string {
  const pathname = usePathname() ?? "/";
  for (const group of NAV_GROUPS) {
    for (const link of group.links) {
      if (isActive(pathname, link.href)) {
        return link.label;
      }
    }
  }
  return "Dashboard";
}
