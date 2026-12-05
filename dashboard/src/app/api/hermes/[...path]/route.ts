import { NextRequest, NextResponse } from "next/server";

/**
 * Server-side proxy: /api/hermes/<path>?<query> → <HERMES_API>/<path>?<query>
 *
 * Why a proxy?
 *   1. The browser stays same-origin → no CORS preflight, no `OPTIONS` 405.
 *   2. The X-Api-Key never reaches the browser bundle. Set HERMES_API_KEY in
 *      the server environment (.env.local for dev) and the secret stays on the
 *      server.
 *
 * Env vars (server-only, no NEXT_PUBLIC_ prefix):
 *   HERMES_API      — upstream base URL (defaults to the local worker on :8080)
 *   HERMES_API_KEY  — value injected as the X-Api-Key header on every call
 */

const HERMES_API =
  process.env.HERMES_API ??
  process.env.NEXT_PUBLIC_HERMES_API ??
  "http://localhost:8080";

const HERMES_API_KEY =
  process.env.HERMES_API_KEY ?? process.env.NEXT_PUBLIC_HERMES_KEY ?? "";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

async function proxy(req: NextRequest, segments: string[]) {
  const path = segments.join("/");
  const search = req.nextUrl.search; // includes leading "?"
  const url = `${HERMES_API.replace(/\/+$/, "")}/${path}${search}`;

  const headers: Record<string, string> = {
    accept: "application/json",
  };
  if (HERMES_API_KEY) headers["X-Api-Key"] = HERMES_API_KEY;

  const init: RequestInit = {
    method: req.method,
    headers,
    cache: "no-store",
  };

  if (req.method !== "GET" && req.method !== "HEAD") {
    const body = await req.text();
    if (body) {
      init.body = body;
      headers["content-type"] =
        req.headers.get("content-type") ?? "application/json";
    }
  }

  let upstream: Response;
  try {
    upstream = await fetch(url, init);
  } catch (e) {
    return NextResponse.json(
      {
        detail: "Upstream fetch failed",
        url,
        error: e instanceof Error ? e.message : String(e),
      },
      { status: 502 },
    );
  }

  const respHeaders = new Headers();
  const ct = upstream.headers.get("content-type");
  if (ct) respHeaders.set("content-type", ct);
  // Defeat any caching on the proxy hop.
  respHeaders.set("cache-control", "no-store");

  const buf = await upstream.arrayBuffer();
  return new NextResponse(buf, {
    status: upstream.status,
    headers: respHeaders,
  });
}

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const { path } = await context.params;
  return proxy(req, path ?? []);
}

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const { path } = await context.params;
  return proxy(req, path ?? []);
}

export async function PATCH(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const { path } = await context.params;
  return proxy(req, path ?? []);
}

export async function DELETE(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const { path } = await context.params;
  return proxy(req, path ?? []);
}
