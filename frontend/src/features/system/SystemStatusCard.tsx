import { useBackendHealth } from "@/features/system/useBackendHealth";

/** Detailed readiness information, read live from GET /api/v1/health/ready. */
export function SystemStatusCard() {
  const health = useBackendHealth();
  const readiness = health.readiness;

  return (
    <section
      aria-labelledby="system-status-title"
      className="bg-card text-card-foreground rounded-lg border p-6"
    >
      <h2 id="system-status-title" className="text-base font-semibold">
        System status
      </h2>
      <p className="text-muted-foreground mt-1 text-sm">{health.detail}</p>

      {readiness ? (
        <dl className="mt-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[max-content_1fr]">
          <dt className="text-muted-foreground">Database</dt>
          <dd>
            {readiness.checks.database.status === "ok"
              ? `Connected (${readiness.checks.database.latency_ms ?? "?"} ms)`
              : `Unavailable (${readiness.checks.database.error ?? "unknown error"})`}
          </dd>
          <dt className="text-muted-foreground">Schema revision</dt>
          <dd>
            {readiness.checks.migrations.current.join(", ") || "none applied"}
            {readiness.checks.migrations.status === "ok"
              ? " (up to date)"
              : ` (expected ${readiness.checks.migrations.expected.join(", ")})`}
          </dd>
          <dt className="text-muted-foreground">Checked at</dt>
          <dd>
            <time dateTime={readiness.timestamp}>
              {new Date(readiness.timestamp).toLocaleString()}
            </time>
          </dd>
        </dl>
      ) : null}
    </section>
  );
}
