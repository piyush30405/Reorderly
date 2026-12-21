import { type BackendState, useBackendHealth } from "@/features/system/useBackendHealth";
import { cn } from "@/lib/utils";

const DOT_CLASSES: Record<BackendState, string> = {
  checking: "bg-muted-foreground animate-pulse",
  online: "bg-emerald-500",
  degraded: "bg-amber-500",
  offline: "bg-red-500",
};

/** Compact, live indicator of API + database readiness, shown in the app header. */
export function BackendStatus({ className }: { className?: string }) {
  const health = useBackendHealth();

  return (
    <div
      role="status"
      aria-live="polite"
      data-state={health.state}
      title={health.detail}
      className={cn(
        "bg-background inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium",
        className,
      )}
    >
      <span aria-hidden="true" className={cn("size-2 rounded-full", DOT_CLASSES[health.state])} />
      <span>{health.label}</span>
    </div>
  );
}
