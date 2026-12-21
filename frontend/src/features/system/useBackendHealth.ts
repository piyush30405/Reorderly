import { useQuery } from "@tanstack/react-query";

import { fetchReadiness, type Readiness } from "@/features/system/api";
import { ApiError, INVALID_RESPONSE_CODE } from "@/lib/api-client";

export const READINESS_QUERY_KEY = ["system", "readiness"] as const;
const POLL_INTERVAL_MS = 15_000;

export type BackendState = "checking" | "online" | "degraded" | "offline";

export interface BackendHealth {
  state: BackendState;
  label: string;
  detail: string;
  readiness?: Readiness;
}

export function describeReadiness(readiness: Readiness): BackendHealth {
  if (readiness.status === "ready") {
    return {
      state: "online",
      label: "Backend connected",
      detail: "API and database are ready.",
      readiness,
    };
  }
  if (readiness.checks.database.status !== "ok") {
    return {
      state: "degraded",
      label: "Database unavailable",
      detail: "The API is running but cannot reach the database.",
      readiness,
    };
  }
  return {
    state: "degraded",
    label: "Migrations pending",
    detail: "The database schema is not at the expected migration revision.",
    readiness,
  };
}

/** Polls the backend readiness endpoint and maps the result to a display state. */
export function useBackendHealth(): BackendHealth {
  const query = useQuery({
    queryKey: READINESS_QUERY_KEY,
    queryFn: ({ signal }) => fetchReadiness(signal),
    refetchInterval: POLL_INTERVAL_MS,
    retry: false,
  });

  if (query.isPending) {
    return { state: "checking", label: "Checking backend…", detail: "Contacting the API." };
  }
  if (query.isError) {
    if (query.error instanceof ApiError && query.error.code === INVALID_RESPONSE_CODE) {
      return {
        state: "offline",
        label: "Unexpected backend response",
        detail: "The health endpoint returned a response the app could not understand.",
      };
    }
    return {
      state: "offline",
      label: "Backend unreachable",
      detail: "The API did not respond. Is the backend container running?",
    };
  }
  return describeReadiness(query.data);
}
