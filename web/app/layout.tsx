import type { Metadata, Viewport } from "next";
import { ReactNode } from "react";
import { AppFrame } from "../components/ui";
import { DEFAULT_LAYOUT, DEFAULT_PALETTE, THEME_BOOT_SCRIPT } from "../lib/theme-boot";
import "./globals.css";

export const metadata: Metadata = {
  title: "Trading Desk",
  description: "Live dashboard for the Kalshi bot, the stock agent, the politician tracker and the follow bots.",
  icons: {
    icon: [
      { url: "/favicon.ico", sizes: "any" },
      { url: "/favicon.svg", type: "image/svg+xml" }
    ]
  }
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" data-palette={DEFAULT_PALETTE} data-layout={DEFAULT_LAYOUT} suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOT_SCRIPT }} />
      </head>
      <body>
        <AppFrame>{children}</AppFrame>
      </body>
    </html>
  );
}
