import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import type { Readiness } from "@/features/system/api";
import { BackendStatus } from "@/features/system/BackendStatus";

function renderWithClient(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function readiness(overrides: Partial<Readiness> = {}): Readiness {
  return {
    status: "ready",
    checks: {
      database: { status: "ok", latency_ms: 1.5, error: null },
      migrations: { status: "ok", current: ["0001"], expected: ["0001"], error: null },
    },
    timestamp: "2026-12-21T10:00:00Z",
    ...overrides,
  };
}

function jsonResponse(body: unknown, status: number): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("BackendStatus", () => {
  it("shows a checking state while the request is in flight", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));

    renderWithClient(<BackendStatus />);

    expect(screen.getByRole("status")).toHaveTextContent("Checking backend");
    expect(screen.getByRole("status")).toHaveAttribute("data-state", "checking");
  });

  it("calls the readiness endpoint and reports a connected backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(readiness(), 200));
    vi.stubGlobal("fetch", fetchMock);

    renderWithClient(<BackendStatus />);

    expect(await screen.findByText("Backend connected")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveAttribute("data-state", "online");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/health/ready", expect.any(Object));
  });

  it("reports a database outage when readiness returns 503", async () => {
    const body = readiness({
      status: "not_ready",
      checks: {
        database: { status: "error", latency_ms: null, error: "OperationalError" },
        migrations: {
          status: "error",
          current: [],
          expected: ["0001"],
          error: "database unavailable",
        },
      },
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(body, 503)));

    renderWithClient(<BackendStatus />);

    expect(await screen.findByText("Database unavailable")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveAttribute("data-state", "degraded");
  });

  it("reports pending migrations when the database is reachable but behind", async () => {
    const body = readiness({
      status: "not_ready",
      checks: {
        database: { status: "ok", latency_ms: 2, error: null },
        migrations: {
          status: "error",
          current: [],
          expected: ["0001"],
          error: "database schema is not at the expected migration head",
        },
      },
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(body, 503)));

    renderWithClient(<BackendStatus />);

    expect(await screen.findByText("Migrations pending")).toBeInTheDocument();
  });

  it("reports an unreachable backend when the request fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    renderWithClient(<BackendStatus />);

    expect(await screen.findByText("Backend unreachable")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveAttribute("data-state", "offline");
  });

  it("treats an unexpected error status as unreachable", async () => {
    const envelope = { error: { code: "internal_error", message: "boom", details: null } };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(envelope, 500)));

    renderWithClient(<BackendStatus />);

    expect(await screen.findByText("Backend unreachable")).toBeInTheDocument();
  });

  it.each([
    ["a JSON body without checks", { status: "not_ready" }],
    ["a JSON body with a non-object database check", { ...readiness(), checks: "down" }],
  ])("reports an unexpected response instead of crashing on a 503 with %s", async (_l, body) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(body, 503)));

    renderWithClient(<BackendStatus />);

    expect(await screen.findByText("Unexpected backend response")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveAttribute("data-state", "offline");
  });
});
