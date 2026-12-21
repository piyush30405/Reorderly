import { Menu, X } from "lucide-react";
import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { NAV_ITEMS } from "@/app/navigation";
import { BackendStatus } from "@/features/system/BackendStatus";
import { cn } from "@/lib/utils";

function PrimaryNav({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <nav aria-label="Primary" className="flex flex-col gap-1 p-3">
      {NAV_ITEMS.map((item) => {
        const Icon = item.icon;
        return (
          <NavLink
            key={item.path}
            to={item.path}
            end={item.path === "/"}
            onClick={onNavigate}
            className={({ isActive }) =>
              cn(
                "focus-visible:ring-ring flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium outline-none focus-visible:ring-2",
                isActive
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
              )
            }
          >
            <Icon aria-hidden="true" className="size-4 shrink-0" />
            <span>{item.label}</span>
          </NavLink>
        );
      })}
    </nav>
  );
}

function Brand() {
  return (
    <div className="flex items-center gap-2 px-6 py-5">
      <span
        aria-hidden="true"
        className="bg-primary text-primary-foreground flex size-8 items-center justify-center rounded-md text-sm font-bold"
      >
        R
      </span>
      <span className="text-lg font-semibold tracking-tight">Reorderly</span>
    </div>
  );
}

export function AppShell() {
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const location = useLocation();
  const current = NAV_ITEMS.find((item) =>
    item.path === "/" ? location.pathname === "/" : location.pathname.startsWith(item.path),
  );

  return (
    <div className="bg-muted/40 text-foreground min-h-svh">
      <a
        href="#main-content"
        className="bg-background sr-only z-50 rounded-md px-3 py-2 text-sm focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>

      {/* Desktop sidebar */}
      <aside className="bg-background fixed inset-y-0 left-0 hidden w-64 border-r md:block">
        <Brand />
        <PrimaryNav />
      </aside>

      {/* Mobile navigation drawer */}
      {mobileNavOpen ? (
        <div className="fixed inset-0 z-40 md:hidden">
          {/* Click-outside convenience for pointer users. It is hidden from assistive
              technology and the tab order: the header toggle is the single accessible
              close control, so screen readers do not hear two "Close navigation" buttons. */}
          <div
            aria-hidden="true"
            data-drawer-backdrop=""
            className="absolute inset-0 bg-black/40"
            onClick={() => setMobileNavOpen(false)}
          />
          <aside className="bg-background relative h-full w-72 border-r">
            <Brand />
            <PrimaryNav onNavigate={() => setMobileNavOpen(false)} />
          </aside>
        </div>
      ) : null}

      <div className="md:pl-64">
        <header className="bg-background/95 sticky top-0 z-30 flex h-14 items-center gap-3 border-b px-4 backdrop-blur md:px-8">
          <button
            type="button"
            className="hover:bg-accent focus-visible:ring-ring rounded-md p-2 outline-none focus-visible:ring-2 md:hidden"
            aria-label={mobileNavOpen ? "Close navigation" : "Open navigation"}
            aria-expanded={mobileNavOpen}
            onClick={() => setMobileNavOpen((open) => !open)}
          >
            {mobileNavOpen ? <X className="size-5" /> : <Menu className="size-5" />}
          </button>
          <p className="truncate text-sm font-medium">{current?.label ?? "Reorderly"}</p>
          <BackendStatus className="ml-auto" />
        </header>

        <main id="main-content" tabIndex={-1} className="mx-auto max-w-6xl px-4 py-8 md:px-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
