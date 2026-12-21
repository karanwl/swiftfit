import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AgentApiKeysSettings } from "@/components/settings/agent-api-keys";

const api = vi.fn();
vi.mock("@/lib/api", () => ({ api: (...args: unknown[]) => api(...args) }));

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AgentApiKeysSettings />
    </QueryClientProvider>,
  );
}

const SAVED = {
  id: "k1", name: "my script", prefix: "sfk_abcdefghij", permissions: [],
  created_at: "2026-12-21T00:00:00Z", last_used_at: null,
};

afterEach(() => api.mockReset());

describe("API keys for agents", () => {
  it("shows a new key once, then only its prefix", async () => {
    let keys: (typeof SAVED)[] = [];
    api.mockImplementation((path: string, options?: { method?: string }) => {
      if (options?.method === "POST") {
        keys = [SAVED];
        return Promise.resolve({ ...SAVED, key: "sfk_abcdefghij_the_rest_of_the_secret" });
      }
      return Promise.resolve({ keys, permissions: [] });
    });
    show();
    expect(await screen.findByText("No keys yet.")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "my script" } });
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));

    expect(await screen.findByText("sfk_abcdefghij_the_rest_of_the_secret")).toBeInTheDocument();
    expect(screen.getByText(/won.t be shown again/i)).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith("/api/settings/api-keys", { method: "POST", body: { name: "my script" } });

    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    await waitFor(() => expect(screen.queryByText("sfk_abcdefghij_the_rest_of_the_secret")).not.toBeInTheDocument());
    expect(await screen.findByText("sfk_abcdefghij…")).toBeInTheDocument();
  });

  it("revokes a key", async () => {
    api.mockImplementation((_path: string, options?: { method?: string }) =>
      Promise.resolve(options?.method === "DELETE" ? { keys: [] } : { keys: [SAVED], permissions: [] }),
    );
    show();
    fireEvent.click(await screen.findByRole("button", { name: "Revoke my script" }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/settings/api-keys/k1", { method: "DELETE" }),
    );
  });
});
