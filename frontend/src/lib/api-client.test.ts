import { describe, expect, it, vi } from "vitest";

import { ApiError, apiRequest, buildHeaders, parseApiError } from "@/lib/api-client";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** Headers actually passed to fetch by the most recent apiRequest call. */
function sentHeaders(fetchMock: ReturnType<typeof vi.fn>): Headers {
  const init = fetchMock.mock.calls.at(-1)?.[1] as RequestInit;
  expect(init.headers).toBeInstanceOf(Headers);
  return init.headers as Headers;
}

describe("buildHeaders", () => {
  it("defaults Accept to JSON when no headers are given", () => {
    expect(buildHeaders().get("Accept")).toBe("application/json");
  });

  it("keeps a caller-supplied Accept header", () => {
    expect(buildHeaders({ Accept: "text/csv" }).get("Accept")).toBe("text/csv");
  });
});

describe("apiRequest header handling", () => {
  const AUTH = "Bearer test-token";
  const CSRF = "csrf-test-value";

  it.each([
    ["a Headers instance", new Headers({ Authorization: AUTH, "X-CSRF-Token": CSRF })],
    ["a plain object", { Authorization: AUTH, "X-CSRF-Token": CSRF }],
    [
      "an array of header pairs",
      [
        ["Authorization", AUTH],
        ["X-CSRF-Token", CSRF],
      ] as [string, string][],
    ],
  ])("preserves Authorization and CSRF headers given as %s", async (_label, headers) => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);

    await apiRequest("/products", { method: "POST", headers });

    const sent = sentHeaders(fetchMock);
    expect(sent.get("Authorization")).toBe(AUTH);
    expect(sent.get("X-CSRF-Token")).toBe(CSRF);
    expect(sent.get("Accept")).toBe("application/json");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/products",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("returns the parsed JSON body on success", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ id: 1 })));

    await expect(apiRequest<{ id: number }>("/things/1")).resolves.toEqual({ id: 1 });
  });

  it("throws an ApiError built from the backend error envelope", async () => {
    const envelope = { error: { code: "not_found", message: "Missing", details: { id: 7 } } };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(envelope, 404)));

    const error = await apiRequest("/things/7").catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 404,
      code: "not_found",
      message: "Missing",
      details: { id: 7 },
    });
  });
});

describe("parseApiError", () => {
  it("falls back to a generic error for a non-JSON body", async () => {
    const response = new Response("<html>Bad gateway</html>", { status: 502 });

    const error = await parseApiError(response);

    expect(error).toMatchObject({ status: 502, code: "http_error" });
  });

  it("falls back to a generic error for JSON that is not an envelope", async () => {
    const error = await parseApiError(jsonResponse({ detail: "nope" }, 400));

    expect(error).toMatchObject({ status: 400, code: "http_error" });
  });
});
