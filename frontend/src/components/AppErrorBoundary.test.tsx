import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { AppErrorBoundary } from "@/components/AppErrorBoundary";

function Thrower(): never {
  throw new Error("internal render failure detail");
}

describe("AppErrorBoundary", () => {
  it("renders its children when nothing fails", () => {
    render(
      <AppErrorBoundary>
        <p>All good</p>
      </AppErrorBoundary>,
    );

    expect(screen.getByText("All good")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows a recoverable fallback instead of a blank page when a child throws", () => {
    // React and the boundary both log the error; keep test output clean.
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

    render(
      <AppErrorBoundary>
        <Thrower />
      </AppErrorBoundary>,
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Something went wrong");
    expect(screen.getByRole("button", { name: "Reload page" })).toBeInTheDocument();
    // Internal error details are logged, never shown to the user.
    expect(alert).not.toHaveTextContent("internal render failure detail");
    expect(consoleError).toHaveBeenCalled();
  });
});
