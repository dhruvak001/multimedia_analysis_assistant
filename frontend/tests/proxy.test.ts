// @vitest-environment node
import type { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { GET, POST } from "@/app/api/[...path]/route";

const context = { params: Promise.resolve({ path: ["conversations"] }) };

function request(method: string, headers: Record<string, string>): NextRequest {
  return {
    method,
    headers: new Headers(headers),
    body: null,
    nextUrl: new URL("http://localhost:3000/api/conversations"),
  } as unknown as NextRequest;
}

afterEach(() => vi.unstubAllGlobals());

describe("API proxy", () => {
  it("refuses a rebound host name, even for reads", async () => {
    const upstream = vi.fn();
    vi.stubGlobal("fetch", upstream);
    const response = await GET(request("GET", { host: "evil.example:3000" }), context);
    expect(response.status).toBe(400);
    expect(upstream).not.toHaveBeenCalled();
  });

  it("refuses cross-site writes", async () => {
    const response = await POST(
      request("POST", { host: "localhost:3000", origin: "http://evil.example" }),
      context,
    );
    expect(response.status).toBe(403);
  });

  it("forwards its own requests", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("{}", { status: 200 })));
    const response = await GET(request("GET", { host: "127.0.0.1:3000" }), context);
    expect(response.status).toBe(200);
  });
});
