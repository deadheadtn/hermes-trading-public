/** @type {import('next').NextConfig} */
const HERMES_API =
  process.env.HERMES_API ??
  process.env.NEXT_PUBLIC_HERMES_API ??
  "http://localhost:8080";

const nextConfig = {
  reactStrictMode: true,

  // Proxy /api/hermes/* → the local worker. Keeps the browser on the same
  // origin, sidestepping CORS preflight entirely. The X-Api-Key is attached
  // server-side by the route handler at src/app/api/hermes/[...path]/route.ts,
  // so this rewrite alone is not sufficient when auth is required — the
  // route handler is the source of truth. We keep the rewrite as a fallback
  // for the unauthenticated public-read mode.
  async rewrites() {
    return [
      {
        source: "/api/hermes-public/:path*",
        destination: `${HERMES_API}/:path*`,
      },
    ];
  },
};

export default nextConfig;
