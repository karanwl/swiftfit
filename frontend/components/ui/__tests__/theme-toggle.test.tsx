import { describe, expect, it, beforeEach, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { THEME_KEY } from "@/lib/theme";







function withSystem(light: boolean) {
  vi.stubGlobal(
    "matchMedia",
    (query: string) =>
      ({
        matches: query.includes("light") ? light : !light,
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
      }) as unknown as MediaQueryList,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe("the panel-lighting toggle", () => {
  it("follows the OS when nothing is stored, and stamps nothing", async () => {
    withSystem(true);
    render(<ThemeToggle />);
    // Reads Light because the OS says light — without anything on <html>, which
    // is what leaves `prefers-color-scheme` in charge.
    await waitFor(() => expect(screen.getByText("Light")).toBeInTheDocument());
    expect(document.documentElement.dataset.theme).toBeUndefined();
  });

  it("stores the opposite of what is showing, and stamps it on <html>", async () => {
    withSystem(false);
    render(<ThemeToggle />);
    await waitFor(() => expect(screen.getByText("Dark")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button"));

    await waitFor(() => expect(screen.getByText("Light")).toBeInTheDocument());
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("light");
  });

  it("honours a stored choice over the OS", async () => {
    window.localStorage.setItem(THEME_KEY, "dark");
    withSystem(true); // OS says light; the stored choice must win
    render(<ThemeToggle />);
    await waitFor(() => expect(screen.getByText("Dark")).toBeInTheDocument());
  });

  it("says what pressing it will do, not what is on", async () => {
    withSystem(false);
    render(<ThemeToggle />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Switch to light panel" })).toBeInTheDocument(),
    );
  });
});
