import type { Config } from "tailwindcss";
import plugin from "tailwindcss/plugin";

/** Every colour is a CSS variable (space-separated RGB channels) so palettes swap at runtime. */
const v = (name: string) => `rgb(var(--${name}) / <alpha-value>)`;

/** A status hue collapses to four roles: soft fill, hairline, solid, readable text. */
const hue = (name: string) => ({
  50: v(`${name}-soft`),
  100: v(`${name}-soft`),
  200: v(`${name}-line`),
  300: v(`${name}-line`),
  400: v(name),
  500: v(name),
  600: v(`${name}-text`),
  700: v(`${name}-text`),
  800: v(`${name}-text`),
  900: v(`${name}-text`),
  950: v(`${name}-text`)
});

const neutral = {
  50: v("n50"),
  100: v("n100"),
  200: v("n200"),
  300: v("n300"),
  400: v("n400"),
  500: v("n500"),
  600: v("n600"),
  700: v("n700"),
  800: v("n800"),
  900: v("n900"),
  950: v("n900")
};

const config: Config = {
  content: [
    "./app/**/*.{ts,tsx}",
    "./components/**/*.{ts,tsx}",
    "./lib/**/*.{ts,tsx}"
  ],
  theme: {
    extend: {
      colors: {
        // Surfaces and text. `white` is the card surface so legacy `bg-white` cards follow the palette.
        white: v("surface"),
        canvas: v("bg"),
        mist: v("bg"),
        ink: v("text"),
        steel: v("text"),
        slate: neutral,
        gray: neutral,
        // Brand accent.
        signal: v("accent"),
        accent: v("accent"),
        accent2: v("accent2"),
        "accent-ink": v("accent-ink"),
        // Status hues.
        ember: v("warn-text"),
        rose: v("neg-text"),
        emerald: hue("pos"),
        green: hue("pos"),
        teal: hue("pos"),
        amber: hue("warn"),
        orange: hue("warn"),
        yellow: hue("warn"),
        red: hue("neg"),
        blue: hue("info"),
        sky: hue("info")
      },
      boxShadow: {
        panel: "var(--shadow-panel)",
        glow: "0 0 0 1px rgb(var(--accent) / 0.25), 0 12px 40px -12px rgb(var(--accent) / 0.45)"
      },
      backgroundImage: {
        halo: "var(--halo)",
        hero: "linear-gradient(135deg, rgb(var(--accent) / 0.95) 0%, rgb(var(--accent2) / 0.9) 100%)"
      },
      keyframes: {
        "rise-in": {
          "0%": { transform: "translateY(14px) scale(0.985)" },
          "100%": { transform: "translateY(0) scale(1)" }
        },
        "pulse-ring": {
          "0%": { transform: "scale(1)", opacity: "0.7" },
          "100%": { transform: "scale(2.6)", opacity: "0" }
        },
        drift: {
          "0%, 100%": { transform: "translate3d(0, 0, 0)" },
          "50%": { transform: "translate3d(3%, -4%, 0)" }
        },
        sheen: {
          "0%": { transform: "translateX(-120%)" },
          "100%": { transform: "translateX(220%)" }
        }
      },
      animation: {
        "rise-in": "rise-in 0.5s cubic-bezier(0.2, 0.7, 0.2, 1) both",
        "pulse-ring": "pulse-ring 1.8s ease-out infinite",
        drift: "drift 14s ease-in-out infinite",
        sheen: "sheen 6s ease-in-out infinite"
      }
    }
  },
  plugins: [
    plugin(({ addVariant }) => {
      addVariant("lay-rail", '[data-layout="rail"] &');
      addVariant("lay-top", '[data-layout="top"] &');
      addVariant("lay-compact", '[data-layout="compact"] &');
    })
  ]
};

export default config;
