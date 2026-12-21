import { API_BASE_URL, parseApiError } from "@/lib/api-client";

export type CheckStatus = "ok" | "error";

export interface Readiness {
  status: "ready" | "not_ready";
  checks: {
    database: { status: CheckStatus; latency_ms: number | null; error: string | null };
    migrations: {
      status: CheckStatus;
      current: string[];
      expected: string[];
      error: string | null;
    };
  };
  timestamp: string;
}

/**
 * GET /api/v1/health/ready.
 *
 * A 503 is not an error here: it carries a readiness body describing what is wrong,
 * which the UI shows. Anything else non-2xx is raised as an ApiError.
 */
export async function fetchReadiness(signal?: AbortSignal): Promise<Readiness> {
  const response = await fetch(`${API_BASE_URL}/health/ready`, {
    headers: { Accept: "application/json" },
    signal,
  });
  if (response.ok || response.status === 503) {
    return (await response.json()) as Readiness;
  }
  throw await parseApiError(response);
}
