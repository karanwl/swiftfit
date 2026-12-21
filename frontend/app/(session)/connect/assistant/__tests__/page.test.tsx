import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ConnectAssistantPage from "@/app/(session)/connect/assistant/page";

let params = new URLSearchParams();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => params,
}));

let user: { email: string } | null = null;
vi.mock("@/lib/session", () => ({
  useSession: () => ({ user, loading: false }),
}));

const api = vi.fn();
vi.mock("@/lib/api", () => ({ api: (...args: unknown[]) => api(...args) }));

function show(search: string) {
  params = new URLSearchParams(search);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ConnectAssistantPage />
    </QueryClientProvider>,
  );
}

const assign = vi.fn();
Object.defineProperty(window, "location", { value: { ...window.location, assign }, writable: true });

afterEach(() => {
  api.mockReset();
  assign.mockReset();
  user = null;
});

describe("connecting an AI assistant", () => {
  it("names the assistant and where it sends you back, before anything is approved", async () => {
    user = { email: "jane@example.com" };
    api.mockResolvedValueOnce({ client_name: "Claude", redirect_host: "claude.ai" });
    show("request=req-1");

    expect(await screen.findByRole("heading", { name: /let claude use swiftfit/i })).toBeInTheDocument();
    expect(screen.getByText("claude.ai")).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith("/api/connect/assistant/requests/req-1");
    expect(api).toHaveBeenCalledTimes(1);
  });

  it("approves and hands the browser back to the assistant", async () => {
    user = { email: "jane@example.com" };
    api
      .mockResolvedValueOnce({ client_name: "Claude", redirect_host: "claude.ai" })
      .mockResolvedValueOnce({ token: "session-token" })
      .mockResolvedValueOnce({ redirect_url: "https://claude.ai/api/mcp/auth_callback?code=c&state=s" });
    show("request=req-1");

    fireEvent.click(await screen.findByRole("button", { name: "Allow" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://claude.ai/api/mcp/auth_callback?code=c&state=s"));
    // The backend refuses an approval carried by the cookie alone (401), and the
    // browser holds no readable token, so the page must fetch one and send it.
    expect(api).toHaveBeenCalledWith("/api/auth/extension-token", { method: "POST" });
    expect(api).toHaveBeenLastCalledWith("/api/connect/assistant/requests/req-1/approve", {
      method: "POST",
      headers: { Authorization: "Bearer session-token" },
    });
  });

  it("says so when the local server is not answering, and offers no Allow", async () => {
    api.mockResolvedValueOnce({ client_name: "ChatGPT", redirect_host: "chatgpt.com" });
    show("request=req-2");

    expect(await screen.findByRole("heading", { name: /connect chatgpt to swiftfit/i })).toBeInTheDocument();
    expect(screen.getByText(/isn't responding/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allow" })).not.toBeInTheDocument();
  });

  it("declines back to the assistant", async () => {
    user = { email: "jane@example.com" };
    api
      .mockResolvedValueOnce({ client_name: "Claude", redirect_host: "claude.ai" })
      .mockResolvedValueOnce({ redirect_url: "https://claude.ai/cb?error=access_denied" });
    show("request=req-1");

    fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://claude.ai/cb?error=access_denied"));
    // Declining hands nothing over, so it must not ask for a token.
    expect(api).not.toHaveBeenCalledWith("/api/auth/extension-token", expect.anything());
  });

  it("explains a dead link instead of offering a button that cannot work", async () => {
    api.mockRejectedValueOnce(new Error("This link has expired. Start connecting again from your assistant."));
    show("request=old");

    expect(await screen.findByText(/has expired/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allow" })).not.toBeInTheDocument();
  });

  it("explains itself when opened without a request", () => {
    show("");
    expect(screen.getByText(/opened by your ai assistant/i)).toBeInTheDocument();
    expect(api).not.toHaveBeenCalled();
  });
});
