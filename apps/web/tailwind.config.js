/** @type {import('tailwindcss').Config} */
// Stagehand design system (Phase 29). Tokens live in src/index.css as CSS
// variables; this file maps them to Tailwind names. See docs/design-system.md.
const hsl = (name) => `hsl(var(--${name}) / <alpha-value>)`;

export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['"Inter Variable"', "ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "sans-serif"],
        mono: ['"JetBrains Mono Variable"', "ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      fontSize: {
        // [size, { lineHeight, letterSpacing }]
        "2xs": ["0.6875rem", { lineHeight: "1rem", letterSpacing: "0.01em" }],
        xs: ["0.75rem", { lineHeight: "1.125rem" }],
        sm: ["0.8125rem", { lineHeight: "1.25rem" }],
        base: ["0.875rem", { lineHeight: "1.375rem" }],
        md: ["0.9375rem", { lineHeight: "1.5rem" }],
        lg: ["1.0625rem", { lineHeight: "1.625rem", letterSpacing: "-0.01em" }],
        xl: ["1.25rem", { lineHeight: "1.75rem", letterSpacing: "-0.015em" }],
        "2xl": ["1.5rem", { lineHeight: "2rem", letterSpacing: "-0.02em" }],
        "3xl": ["1.875rem", { lineHeight: "2.25rem", letterSpacing: "-0.025em" }],
        "4xl": ["2.5rem", { lineHeight: "2.75rem", letterSpacing: "-0.03em" }],
        "5xl": ["3.25rem", { lineHeight: "3.5rem", letterSpacing: "-0.035em" }],
        "6xl": ["4rem", { lineHeight: "4.125rem", letterSpacing: "-0.04em" }],
      },
      colors: {
        border: hsl("border"),
        "border-strong": hsl("border-strong"),
        input: hsl("input"),
        ring: hsl("ring"),
        background: hsl("background"),
        foreground: hsl("foreground"),
        surface: {
          DEFAULT: hsl("surface"),
          raised: hsl("surface-raised"),
          overlay: hsl("surface-overlay"),
          sunken: hsl("surface-sunken"),
        },
        primary: { DEFAULT: hsl("primary"), foreground: hsl("primary-foreground") },
        secondary: { DEFAULT: hsl("secondary"), foreground: hsl("secondary-foreground") },
        muted: { DEFAULT: hsl("muted"), foreground: hsl("muted-foreground") },
        subtle: hsl("subtle"),
        card: { DEFAULT: hsl("card"), foreground: hsl("card-foreground") },
        accent: {
          DEFAULT: hsl("accent"),
          foreground: hsl("accent-foreground"),
          violet: hsl("violet"),
          indigo: hsl("indigo"),
          cyan: hsl("cyan"),
        },
        violet: hsl("violet"),
        indigo: hsl("indigo"),
        cyan: hsl("cyan"),
        destructive: { DEFAULT: hsl("destructive"), foreground: hsl("destructive-foreground") },
        success: { DEFAULT: hsl("success"), foreground: hsl("success-foreground") },
        warning: { DEFAULT: hsl("warning"), foreground: hsl("warning-foreground") },
        info: { DEFAULT: hsl("info"), foreground: hsl("info-foreground") },
      },
      borderRadius: {
        xs: "4px",
        sm: "6px",
        md: "8px",
        lg: "10px",
        xl: "14px",
        "2xl": "18px",
      },
      boxShadow: {
        // Elevation: a hairline top highlight plus a soft, dark drop.
        e1: "inset 0 1px 0 0 hsl(0 0% 100% / 0.04), 0 1px 2px 0 hsl(240 10% 2% / 0.5)",
        e2: "inset 0 1px 0 0 hsl(0 0% 100% / 0.05), 0 8px 24px -8px hsl(240 10% 2% / 0.7)",
        e3: "inset 0 1px 0 0 hsl(0 0% 100% / 0.06), 0 24px 64px -16px hsl(240 10% 2% / 0.85)",
        glow: "0 0 0 1px hsl(var(--violet) / 0.35), 0 0 24px -4px hsl(var(--violet) / 0.45)",
        "glow-cyan": "0 0 0 1px hsl(var(--cyan) / 0.35), 0 0 24px -4px hsl(var(--cyan) / 0.4)",
        focus: "0 0 0 2px hsl(var(--background)), 0 0 0 4px hsl(var(--ring) / 0.7)",
      },
      transitionTimingFunction: {
        out: "cubic-bezier(0.16, 1, 0.3, 1)",
        "in-out": "cubic-bezier(0.65, 0, 0.35, 1)",
        spring: "cubic-bezier(0.34, 1.56, 0.64, 1)",
      },
      transitionDuration: {
        fast: "120ms",
        base: "200ms",
        slow: "320ms",
        slower: "560ms",
      },
      keyframes: {
        "fade-in": { from: { opacity: "0" }, to: { opacity: "1" } },
        "fade-up": { from: { opacity: "0", transform: "translateY(6px)" }, to: { opacity: "1", transform: "none" } },
        "scale-in": { from: { opacity: "0", transform: "scale(0.97)" }, to: { opacity: "1", transform: "none" } },
        "slide-in-right": { from: { opacity: "0", transform: "translateX(12px)" }, to: { opacity: "1", transform: "none" } },
        shimmer: { from: { backgroundPosition: "-200% 0" }, to: { backgroundPosition: "200% 0" } },
        "pulse-ring": {
          "0%": { boxShadow: "0 0 0 0 hsl(var(--pulse-color, var(--violet)) / 0.55)" },
          "70%": { boxShadow: "0 0 0 6px hsl(var(--pulse-color, var(--violet)) / 0)" },
          "100%": { boxShadow: "0 0 0 0 hsl(var(--pulse-color, var(--violet)) / 0)" },
        },
        "dash-flow": { to: { strokeDashoffset: "-24" } },
        "spin-slow": { to: { transform: "rotate(360deg)" } },
        "event-in": {
          from: { opacity: "0", transform: "translateY(-4px)", backgroundColor: "hsl(var(--violet) / 0.12)" },
          to: { opacity: "1", transform: "none", backgroundColor: "transparent" },
        },
      },
      animation: {
        "fade-in": "fade-in 200ms cubic-bezier(0.16, 1, 0.3, 1) both",
        "fade-up": "fade-up 320ms cubic-bezier(0.16, 1, 0.3, 1) both",
        "scale-in": "scale-in 200ms cubic-bezier(0.16, 1, 0.3, 1) both",
        "slide-in-right": "slide-in-right 240ms cubic-bezier(0.16, 1, 0.3, 1) both",
        shimmer: "shimmer 1.6s linear infinite",
        "pulse-ring": "pulse-ring 1.8s cubic-bezier(0.16, 1, 0.3, 1) infinite",
        "dash-flow": "dash-flow 0.9s linear infinite",
        "spin-slow": "spin-slow 2.4s linear infinite",
        "event-in": "event-in 700ms cubic-bezier(0.16, 1, 0.3, 1) both",
      },
    },
  },
  plugins: [],
};
