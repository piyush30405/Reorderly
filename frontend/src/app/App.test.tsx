import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { App } from "@/app/App";

describe("App with a malformed readiness response", () => {
  it.each([
    ["a JSON body without checks", JSON.stringify({ status: "not_ready" })],
    ["an HTML maintenance page", "<html><body>Down for maintenance</body></html>"],
  ])("keeps the whole application usable when a 503 carries %s", async (_label, body) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(body, { status: 503, headers: { "Content-Type": "application/json" } }),
      ),
    );

    render(<App />);

    // The header indicator reports the problem instead of crashing. (Wait for the final
    // text: the status element exists immediately in its "checking" state.)
    expect(await screen.findByText("Unexpected backend response")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveAttribute("data-state", "offline");
    // The rest of the app is still rendered and usable.
    expect(screen.getByRole("navigation", { name: "Primary" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Overview" })).toBeInTheDocument();
    // The error boundary fallback was not needed.
    expect(screen.queryByText("Something went wrong")).not.toBeInTheDocument();
  });
});
