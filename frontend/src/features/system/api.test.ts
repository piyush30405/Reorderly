import { describe, expect, it, vi } from "vitest";

import { fetchReadiness, isReadiness, type Readiness } from "@/features/system/api";
import { ApiError } from "@/lib/api-client";

const VALID: Readiness = {
  status: "not_ready",
  checks: {
    database: { status: "error", latency_ms: null, error: "TimeoutError" },
    migrations: { status: "error", current: [], expected: ["0001"], error: "unavailable" },
  },
  timestamp: "2026-12-21T10:00:00Z",
};

function respond(body: string, status: number): void {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(body, { status, headers: { "Content-Type": "application/json" } }),
    ),
  );
}

describe("isReadiness", () => {
  it("accepts a well-formed readiness body", () => {
    expect(isReadiness(VALID)).toBe(true);
  });

  it.each([
    ["null", null],
    ["an array", []],
    ["a string", "Service Unavailable"],
    ["missing checks", { status: "not_ready", timestamp: "t" }],
    ["unknown status", { ...VALID, status: "maintenance" }],
    ["missing timestamp", { status: VALID.status, checks: VALID.checks }],
    ["database not an object", { ...VALID, checks: { ...VALID.checks, database: "down" } }],
    [
      "non-numeric latency",
      {
        ...VALID,
        checks: { ...VALID.checks, database: { ...VALID.checks.database, latency_ms: "1ms" } },
      },
    ],
    [
      "non-array migration revisions",
      {
        ...VALID,
        checks: {
          ...VALID.checks,
          migrations: { ...VALID.checks.migrations, current: "0001" },
        },
      },
    ],
  ])("rejects %s", (_label, body) => {
    expect(isReadiness(body)).toBe(false);
  });
});

describe("fetchReadiness", () => {
  it("returns a valid 503 readiness body instead of throwing", async () => {
    respond(JSON.stringify(VALID), 503);

    await expect(fetchReadiness()).resolves.toEqual(VALID);
  });

  it.each([
    ["a 503 HTML page", "<html><body>Service Unavailable</body></html>", 503],
    ["a 503 empty body", "", 503],
    ["a 503 JSON object of the wrong shape", JSON.stringify({ status: "not_ready" }), 503],
    ["a 503 JSON error envelope", JSON.stringify({ error: { code: "x", message: "y" } }), 503],
    ["a 200 JSON object of the wrong shape", JSON.stringify({ ok: true }), 200],
  ])("rejects %s with an invalid_response ApiError", async (_label, body, status) => {
    respond(body, status);

    const error = await fetchReadiness().catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status, code: "invalid_response" });
  });
});
