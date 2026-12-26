/**
 * Same-origin proxy to the FastAPI backend.
 *
 * The browser never sees the API key. Only known Host names are served, so a page
 * cannot reach this by re-pointing its own domain at localhost (DNS rebinding),
 * and any state-changing request must come from this origin.
 */
import type { NextRequest } from "next/server";

export const dynamic = "force-dynamic";

const FORWARDED = ["content-type", "content-length", "accept", "x-request-id"];
const RETURNED = [
  "content-type",
  "content-disposition",
  "cache-control",
  "x-request-id",
  "x-accel-buffering",
];

function failure(status: number, code: string, message: string): Response {
  return Response.json({ error: { code, message } }, { status });
}

function isKnownHost(request: NextRequest): boolean {
  const allowed = (process.env.ALLOWED_HOSTS || "localhost,127.0.0.1").split(",");
  const hostname = (request.headers.get("host") ?? "").replace(/:\d+$/, "");
  return allowed.some((host) => host.trim() === hostname);
}

function isCrossSite(request: NextRequest): boolean {
  const origin = request.headers.get("origin");
  if (!origin) return false;
  try {
    return new URL(origin).host !== request.headers.get("host");
  } catch {
    return true;
  }
}

async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  if (!isKnownHost(request)) {
    return failure(400, "bad_host", "This host name is not allowed.");
  }
  const { path } = await context.params;
  if (path.some((part) => part === "." || part === "..")) {
    return failure(400, "bad_request", "Invalid path.");
  }
  const hasBody = request.method !== "GET" && request.method !== "HEAD";
  if (request.method !== "GET" && request.method !== "HEAD" && isCrossSite(request)) {
    return failure(403, "forbidden", "Cross-site requests are not allowed.");
  }

  const headers = new Headers();
  for (const name of FORWARDED) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  if (process.env.API_KEY) headers.set("x-api-key", process.env.API_KEY);

  const backend = process.env.BACKEND_URL ?? "http://localhost:8000";
  const target = `${backend}/api/${path.map(encodeURIComponent).join("/")}${request.nextUrl.search}`;
  try {
    const upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? request.body : undefined,
      cache: "no-store",
      // Required by Node when streaming a request body through.
      ...({ duplex: "half" } as object),
    });
    const responseHeaders = new Headers();
    for (const name of RETURNED) {
      const value = upstream.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
  } catch {
    return failure(502, "backend_unreachable", "The server is not responding.");
  }
}

export { proxy as DELETE, proxy as GET, proxy as PATCH, proxy as POST };
