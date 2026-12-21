import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { UpdateSettings } from "@/components/settings/updates";
import { UpdateBanner } from "@/components/shell";

const api = vi.fn();
vi.mock("@/lib/api", () => ({ api: (...args: unknown[]) => api(...args) }));

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const NEWER = {
  current: "1.1.0", enabled: true, locked_off: false, latest: "1.2.0",
  url: "https://github.com/karanwl/swiftfit/releases/tag/v1.2.0", update_available: true,
};

beforeEach(() => window.localStorage.clear());
afterEach(() => api.mockReset());

describe("update notice", () => {
  it("offers a newer release and stays dismissed for that version", async () => {
    api.mockResolvedValue(NEWER);
    const { unmount } = show(<UpdateBanner />);
    expect(await screen.findByText(/is available/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute("href", NEWER.url);
    fireEvent.click(screen.getByRole("button", { name: "Dismiss the update notice" }));
    await waitFor(() => expect(screen.queryByText(/is available/)).not.toBeInTheDocument());
    unmount();

    show(<UpdateBanner />);
    await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/is available/)).not.toBeInTheDocument();
  });

  it("comes back for the next version after a dismissal", async () => {
    window.localStorage.setItem("swiftfit_update_dismissed", "1.2.0");
    api.mockResolvedValue({ ...NEWER, latest: "1.3.0" });
    show(<UpdateBanner />);
    expect(await screen.findByText("1.3.0")).toBeInTheDocument();
  });

  it("says nothing when up to date", async () => {
    api.mockResolvedValue({ ...NEWER, latest: "1.1.0", update_available: false });
    show(<UpdateBanner />);
    await waitFor(() => expect(api).toHaveBeenCalled());
    expect(screen.queryByText(/is available/)).not.toBeInTheDocument();
  });
});

describe("Settings → Updates", () => {
  it("shows the version and turns checking off", async () => {
    api.mockImplementation((_path: string, options?: { method?: string; body?: { enabled: boolean } }) =>
      Promise.resolve(options?.method === "PUT"
        ? { ...NEWER, enabled: false, latest: null, update_available: false }
        : NEWER),
    );
    show(<UpdateSettings />);
    expect(await screen.findByText(/Download it/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: "Check for new versions" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/app/update-check", { method: "PUT", body: { enabled: false } }),
    );
    expect(await screen.findByText(/Update checks are off/)).toBeInTheDocument();
  });

  it("cannot be turned on when the environment locked it off", async () => {
    api.mockResolvedValue({ ...NEWER, enabled: false, locked_off: true, update_available: false, latest: null });
    show(<UpdateSettings />);
    expect(await screen.findByText(/SWIFTFIT_UPDATE_CHECK=0/)).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Check for new versions" })).toBeDisabled();
  });
});
