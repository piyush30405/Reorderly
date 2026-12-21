import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { NAV_ITEMS } from "@/app/navigation";
import { AppRoutes } from "@/app/routes";

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AppShell navigation", () => {
  beforeEach(() => {
    // The header's backend indicator fetches readiness; keep it pending for these tests.
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
  });

  it("renders all eleven navigation modules in the required order", () => {
    renderAt("/");

    const nav = screen.getByRole("navigation", { name: "Primary" });
    const labels = within(nav)
      .getAllByRole("link")
      .map((link) => link.textContent);

    expect(labels).toEqual([
      "Overview",
      "POS Checkout",
      "Products",
      "Inventory and Batches",
      "Goods Receiving",
      "FreshGuard",
      "AI Insights",
      "Replenishment Recommendations",
      "Alerts and Notifications",
      "Sales and Returns",
      "Settings",
    ]);
    expect(NAV_ITEMS).toHaveLength(11);
  });

  it("shows an honest placeholder instead of fake data for unbuilt modules", () => {
    renderAt("/products");

    expect(screen.getByRole("heading", { level: 1, name: "Products" })).toBeInTheDocument();
    expect(screen.getByText("Not implemented yet")).toBeInTheDocument();
    expect(screen.getByText("Phase 2")).toBeInTheDocument();
  });

  it("marks the current page as active and navigates on click", async () => {
    const user = userEvent.setup();
    renderAt("/");
    const nav = screen.getByRole("navigation", { name: "Primary" });

    expect(within(nav).getByRole("link", { name: "Overview" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await user.click(within(nav).getByRole("link", { name: "FreshGuard" }));

    expect(screen.getByRole("heading", { level: 1, name: "FreshGuard" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "FreshGuard" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("renders a not-found page for unknown routes", () => {
    renderAt("/no-such-page");

    expect(screen.getByRole("heading", { level: 1, name: "Page not found" })).toBeInTheDocument();
  });

  it("exposes exactly one accessible close control while the mobile drawer is open", async () => {
    const user = userEvent.setup();
    renderAt("/");

    await user.click(screen.getByRole("button", { name: "Open navigation" }));

    // Regression: the backdrop must not add a second button with the same name.
    const closeButtons = screen.getAllByRole("button", { name: "Close navigation" });
    expect(closeButtons).toHaveLength(1);
    expect(closeButtons[0]).toHaveAttribute("aria-expanded", "true");

    await user.click(closeButtons[0]);

    expect(screen.queryByRole("button", { name: "Close navigation" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open navigation" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
  });

  it("still closes the mobile drawer when the backdrop is clicked", async () => {
    const user = userEvent.setup();
    const { container } = renderAt("/");

    await user.click(screen.getByRole("button", { name: "Open navigation" }));
    const backdrop = container.querySelector("[data-drawer-backdrop]");
    expect(backdrop).not.toBeNull();
    expect(backdrop).toHaveAttribute("aria-hidden", "true");

    await user.click(backdrop as Element);

    expect(screen.getByRole("button", { name: "Open navigation" })).toBeInTheDocument();
  });
});
