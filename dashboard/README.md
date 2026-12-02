# Hermes Trading Dashboard

Read-only Next.js dashboard for the Hermes Trading worker. Renders open
positions, trade history, equity curve, regime breakdown, asset config and the
strategy mutation log. Auto-refreshes every 60 seconds.

This replaces the previous static `index.html` (kept as `index.legacy.html` for
reference).

## Stack

- Next.js 14 (App Router) + React 18 + TypeScript
- Tailwind CSS 3 (dark theme ported 1:1 from the legacy dashboard)
- Chart.js 4 for the equity curve

## Develop

```bash
cd dashboard
npm install
npm run dev
# → http://localhost:3000
```

## How it talks to the worker

By default the browser hits a same-origin Next.js route at `/api/hermes/...`
which proxies to the upstream Hermes worker:

```
browser  →  /api/hermes/status      (Next.js, same origin)
            └── server-side fetch ─→  ${HERMES_API}/status   (with X-Api-Key)
```

Two big wins from this proxy:

- **No CORS preflight.** The browser never makes a cross-origin request, so we
  don&rsquo;t care about the worker&rsquo;s CORS config.
- **The API key never reaches the browser.** It&rsquo;s read from
  `HERMES_API_KEY` on the server and injected as `X-Api-Key` by the route
  handler.

## Configuration

Copy `.env.example` to `.env.local` and fill in the values you need. All vars
are optional; sensible defaults are baked in.

| Variable                  | Scope         | Purpose                                         |
| ------------------------- | ------------- | ----------------------------------------------- |
| `HERMES_API`              | server-only   | Upstream worker URL used by the proxy           |
| `HERMES_API_KEY`          | server-only   | `X-Api-Key` value injected by the proxy         |
| `NEXT_PUBLIC_HERMES_API`  | client+server | Forces *direct* mode (browser → worker, no proxy) |
| `NEXT_PUBLIC_HERMES_KEY`  | client+server | API key for direct mode (visible in the bundle!)  |

**Restart the dev server after editing `.env.local`** — Next.js only reads it
at boot.

## Direct mode (advanced)

You can bypass the proxy by setting `NEXT_PUBLIC_HERMES_API` to the worker URL,
or by overriding at runtime:

```
http://localhost:3000/?api=http://localhost:8080
```

In this mode the browser calls the worker directly and the worker **must**
allow CORS for your dashboard origin. If the worker also enforces
`HERMES_READ_KEY` you need to provide the key client-side. Three ways, in
priority order:

1. **Build-time default:** set `NEXT_PUBLIC_HERMES_KEY` before `npm run build`.
2. **Runtime URL param:** visit `?key=<your-read-key>` once. The key is saved
   to `localStorage` (`hermes.apiKey`) and stripped from the URL.
3. **In-app prompt:** if any call returns `401`, a yellow banner appears with
   a password input. Paste the key, hit *Save key &amp; retry*.

Use the *Clear* button on the banner (or `localStorage.removeItem('hermes.apiKey')`
in DevTools) to reset.



## Build & start

```bash
npm run build
npm run start    # serves the production build on :3000
```

## Type-check / lint

```bash
npm run typecheck
npm run lint
```

## Endpoints consumed

All requests are `GET`, no auth required when `HERMES_READ_KEY` is unset on the
worker.

| Path                 | Used for                              |
| -------------------- | ------------------------------------- |
| `/status`            | mode, heartbeat, iteration, last regime |
| `/strategy`          | per-asset overrides + global config     |
| `/trades?limit=200`  | open positions, trade history, equity  |
| `/orders?limit=100`  | live execution feed (fills/requests/errors) |
| `/score?limit=200`   | composite score + components           |
| `/hypotheses?limit=50` | strategy mutation log                |

Per-endpoint failures are isolated: if `/score` is down the rest of the
dashboard still renders, with a yellow banner listing the failing calls.

## Project layout

```
dashboard/
├── src/
│   ├── app/
│   │   ├── globals.css       # Tailwind + base styles
│   │   ├── layout.tsx        # Root layout
│   │   └── page.tsx          # Main dashboard (client component)
│   ├── components/
│   │   ├── Header.tsx        # Sticky header (mode + status pill + refresh)
│   │   ├── StatsGrid.tsx     # 8 KPI cards
│   │   ├── EquityChart.tsx   # Chart.js cumulative PnL%
│   │   ├── Cards.tsx         # GoalProgress, PairTabs, RegimeBreakdown, …
│   │   └── Tables.tsx        # OpenPositions, TradeHistory, LiveOrders
│   └── lib/
│       ├── types.ts          # API response shapes
│       ├── format.ts         # fmtDate / fmtAge / fmtPrice / pnlSgn
│       ├── stats.ts          # computeAdvancedStats (WR, R:R, Sharpe, DD)
│       ├── styles.ts         # regime/reason/direction → Tailwind classes
│       └── api.ts            # fetchSnapshot + getApiHost (?api= override)
├── tailwind.config.ts
├── postcss.config.mjs
├── next.config.mjs
└── tsconfig.json
```
