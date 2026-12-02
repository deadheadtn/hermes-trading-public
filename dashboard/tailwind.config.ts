import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        // Mirror the original CSS variables from the legacy dashboard
        bg: "#0d0f14",
        panel: "#12151d",
        "panel-2": "#1a1f2e",
        border: "#1e2330",
        "border-strong": "#2a3045",
        text: "#e2e8f0",
        "text-dim": "#94a3b8",
        "text-faint": "#64748b",
        "text-faintest": "#475569",
        accent: "#6c8cff",
        green: "#22c55e",
        red: "#ef4444",
        yellow: "#f59e0b",
        orange: "#fb923c",
        blue: "#60a5fa",
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "monospace"],
      },
      keyframes: {
        pulseDot: {
          "0%, 100%": { opacity: "1" },
          "50%": { opacity: "0.4" },
        },
        spin: {
          to: { transform: "rotate(360deg)" },
        },
      },
      animation: {
        "pulse-dot": "pulseDot 2s infinite",
        spin: "spin 0.7s linear infinite",
      },
    },
  },
  plugins: [],
};

export default config;
