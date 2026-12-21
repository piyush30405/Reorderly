/**
 * Minimal API client for the Reorderly backend.
 *
 * All backend endpoints live under /api/v1. In development the Vite dev server proxies
 * /api to the FastAPI container, so the browser talks to a single origin.
 */

export const API_BASE_URL: string = import.meta.env.VITE_API_BASE_URL ?? "/api/v1";

/** Shape of the backend's structured error envelope (NFR-01). */
interface ErrorEnvelope {
  error: { code: string; message: string; details?: unknown };
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;

  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

function isErrorEnvelope(value: unknown): value is ErrorEnvelope {
  if (typeof value !== "object" || value === null || !("error" in value)) return false;
  const error = (value as { error: unknown }).error;
  return (
    typeof error === "object" &&
    error !== null &&
    typeof (error as { code?: unknown }).code === "string" &&
    typeof (error as { message?: unknown }).message === "string"
  );
}

/** Convert a non-2xx response into an ApiError, using the backend envelope when present. */
export async function parseApiError(response: Response): Promise<ApiError> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // Non-JSON body (e.g. a proxy error page); fall through to a generic error.
  }
  if (isErrorEnvelope(body)) {
    return new ApiError(response.status, body.error.code, body.error.message, body.error.details);
  }
  return new ApiError(
    response.status,
    "http_error",
    `Request failed with status ${response.status}`,
  );
}

/** Error code used when a response body is not what the client expected. */
export const INVALID_RESPONSE_CODE = "invalid_response";

/**
 * Normalise any `HeadersInit` (a `Headers` instance, a plain object or an array of
 * `[name, value]` pairs) into a `Headers` object and default `Accept` to JSON.
 *
 * Object spread must not be used here: spreading a `Headers` instance copies nothing,
 * which would silently drop headers such as `Authorization` or CSRF tokens.
 */
export function buildHeaders(init?: HeadersInit): Headers {
  const headers = new Headers(init);
  if (!headers.has("Accept")) {
    headers.set("Accept", "application/json");
  }
  return headers;
}

/** JSON request helper for 2xx-only endpoints. */
export async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: buildHeaders(init?.headers),
  });
  if (!response.ok) {
    throw await parseApiError(response);
  }
  return (await response.json()) as T;
}
