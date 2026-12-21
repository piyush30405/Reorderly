import { Route, Routes } from "react-router";

import { AppShell } from "@/app/AppShell";
import { NAV_ITEMS } from "@/app/navigation";
import { SystemStatusCard } from "@/features/system/SystemStatusCard";
import { NotFoundPage } from "@/pages/NotFoundPage";
import { PlaceholderPage } from "@/pages/PlaceholderPage";

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<AppShell />}>
        {NAV_ITEMS.map((item) =>
          item.path === "/" ? (
            <Route
              key={item.path}
              index
              element={
                <PlaceholderPage item={item}>
                  <SystemStatusCard />
                </PlaceholderPage>
              }
            />
          ) : (
            <Route
              key={item.path}
              path={item.path.slice(1)}
              element={<PlaceholderPage item={item} />}
            />
          ),
        )}
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
