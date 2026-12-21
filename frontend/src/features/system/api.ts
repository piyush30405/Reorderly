import { API_BASE_URL, ApiError, INVALID_RESPONSE_CODE, parseApiError } from "@/lib/api-client";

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

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isCheckStatus(value: unknown): value is CheckStatus {
  return value === "ok" || value === "error";
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

/**
 * Runtime check that a parsed body really is a readiness response.
 *
 * The backend is not the only thing that can answer with HTTP 503 (a proxy, load
 * balancer or maintenance page can too), so the body must be verified before the UI
 * reads nested fields from it.
 */
export function isReadiness(value: unknown): value is Readiness {
  if (!isRecord(value) || !isRecord(value.checks)) return false;
  const { database, migrations } = value.checks;
  return (
    (value.status === "ready" || value.status === "not_ready") &&
    typeof value.timestamp === "string" &&
    isRecord(database) &&
    isCheckStatus(database.status) &&
    (database.latency_ms === null || typeof database.latency_ms === "number") &&
    isNullableString(database.error) &&
    isRecord(migrations) &&
    isCheckStatus(migrations.status) &&
    isStringArray(migrations.current) &&
    isStringArray(migrations.expected) &&
    isNullableString(migrations.error)
  );
}

/**
 * GET /api/v1/health/ready.
 *
 * A 503 is not an error here: it carries a readiness body describing what is wrong,
 * which the UI shows. Bodies that are not valid JSON or not a readiness object (from
 * either 200 or 503) raise an ApiError with code `invalid_response`; any other non-2xx
 * status is raised as an ApiError from the backend's error envelope.
 */
export async function fetchReadiness(signal?: AbortSignal): Promise<Readiness> {
  const response = await fetch(`${API_BASE_URL}/health/ready`, {
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok && response.status !== 503) {
    throw await parseApiError(response);
  }

  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError(
      response.status,
      INVALID_RESPONSE_CODE,
      "Readiness response was not valid JSON",
    );
  }
  if (!isReadiness(body)) {
    throw new ApiError(
      response.status,
      INVALID_RESPONSE_CODE,
      "Readiness response had an unexpected structure",
    );
  }
  return body;
}
