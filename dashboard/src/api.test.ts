import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "./api";

const html = "<html><body><h1>502 Bad Gateway</h1></body></html>";

function mockFetch(body: string, status: number, statusText = "") {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(body, { status, statusText })));
}

describe("request: non-JSON responses", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("an HTML 502 gives an ApiError with the status, not a JSON SyntaxError", async () => {
    mockFetch(html, 502, "Bad Gateway");
    const e = await api.liveStatus().catch((x) => x);
    expect(e).toBeInstanceOf(ApiError);
    expect(e.status).toBe(502);
    expect(e.message).toBe("HTTP 502 Bad Gateway");
  });

  it("without a status text: HTTP <status>", async () => {
    mockFetch(html, 504);
    await expect(api.liveStatus()).rejects.toMatchObject({ status: 504, message: "HTTP 504" });
  });

  it("an OK response that is not JSON", async () => {
    mockFetch(html, 200);
    await expect(api.liveStatus()).rejects.toMatchObject({ status: 200, message: "Unexpected response from server" });
  });

  it("JSON errors still use the server's detail", async () => {
    mockFetch(JSON.stringify({ detail: "No such employee" }), 404, "Not Found");
    await expect(api.liveStatus()).rejects.toMatchObject({ status: 404, message: "No such employee" });
  });
});
