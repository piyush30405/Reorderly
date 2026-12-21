import type { ReactNode } from "react";

import type { NavItem } from "@/app/navigation";
import { Badge } from "@/components/ui/badge";

interface PlaceholderPageProps {
  item: NavItem;
  children?: ReactNode;
}

/**
 * Honest placeholder for a module that has not been built yet. It deliberately shows
 * no metrics or sample rows (CLAUDE.md: no hardcoded dashboard data, no mock data to
 * conceal missing backend functionality).
 */
export function PlaceholderPage({ item, children }: PlaceholderPageProps) {
  const Icon = item.icon;
  return (
    <section aria-labelledby="page-title" className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="space-y-1">
          <h1 id="page-title" className="text-2xl font-semibold tracking-tight">
            {item.label}
          </h1>
          <p className="text-muted-foreground max-w-2xl text-sm">{item.description}</p>
        </div>
        {item.ownerOnly ? <Badge variant="outline">Owner only</Badge> : null}
      </header>

      <div className="bg-card text-card-foreground flex flex-col items-center gap-3 rounded-lg border border-dashed px-6 py-12 text-center">
        <Icon aria-hidden="true" className="text-muted-foreground size-8" />
        <p className="font-medium">Not implemented yet</p>
        <p className="text-muted-foreground max-w-md text-sm">
          This module is planned for <Badge variant="secondary">{item.plannedPhase}</Badge>. It
          will show live data from the backend once that module exists.
        </p>
      </div>

      {children}
    </section>
  );
}
