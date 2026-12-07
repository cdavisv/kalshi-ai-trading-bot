"use client";

import clsx from "clsx";
import Link from "next/link";
import { usePathname } from "next/navigation";

type NavGroup = { label: string; links: Array<{ href: string; label: string }> };

export const NAV_GROUPS: NavGroup[] = [
  {
    label: "Kalshi",
    links: [
      { href: "/", label: "Overview" },
      { href: "/live-trade", label: "Live Trade" },
      { href: "/quick-flip", label: "Quick Flip" },
      { href: "/weather", label: "Weather" },
      { href: "/markets", label: "Markets" },
      { href: "/portfolio", label: "Portfolio" },
      { href: "/safety", label: "Safety" },
      { href: "/analysis", label: "Analysis" }
    ]
  },
  {
    label: "Stocks",
    links: [
      { href: "/stocks", label: "Stock Agent" },
      { href: "/politicians", label: "Politicians" },
      { href: "/follow", label: "Follow Bots" }
    ]
  }
];

function isActive(pathname: string, href: string): boolean {
  return href === "/" ? pathname === "/" : pathname === href || pathname.startsWith(`${href}/`);
}

export function MainNav() {
  const pathname = usePathname() ?? "/";
  return (
    <nav aria-label="Main" className="flex flex-col gap-2 lg:items-end">
      {NAV_GROUPS.map((group) => (
        <div key={group.label} className="flex flex-wrap items-center gap-1.5">
          <span className="w-14 text-[11px] font-semibold uppercase tracking-[0.2em] text-slate-400">{group.label}</span>
          {group.links.map((link) => {
            const active = isActive(pathname, link.href);
            return (
              <Link
                key={link.href}
                href={link.href}
                aria-current={active ? "page" : undefined}
                className={clsx(
                  "rounded-full px-3.5 py-1.5 text-sm font-medium transition",
                  active
                    ? "bg-steel text-white shadow-sm"
                    : "text-slate-600 hover:bg-white hover:text-signal hover:shadow-sm"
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
