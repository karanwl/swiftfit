import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AiProviderSettings } from "@/components/settings/ai-provider";
import type { AiSettings } from "@/lib/ai-settings";

const api = vi.fn();
vi.mock("@/lib/api", () => ({ api: (...args: unknown[]) => api(...args) }));

function settings(over: Partial<AiSettings> = {}): AiSettings {
  return {
    mode: "",
    ready: false,
    active: null,
    choice: { provider: "", fast_model: "", strong_model: "" },
    local_base_url_hint: "http://localhost:11434/v1",
    providers: [
      {
        id: "anthropic", label: "Anthropic (Claude)", key_url: "https://console.anthropic.com/settings/keys",
        has_key: false, needs_key: true, needs_base_url: false, base_url: "",
        default_models: { fast: "claude-haiku", strong: "claude-sonnet" },
      },
      {
        id: "selfhost", label: "Local model (Ollama, LM Studio…)", key_url: "",
        has_key: false, needs_key: false, needs_base_url: true, base_url: "", default_models: {},
      },
    ],
    ...over,
  };
}

function show(onSaved?: () => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AiProviderSettings onSaved={onSaved} />
    </QueryClientProvider>,
  );
}

afterEach(() => api.mockReset());

async function pickProvider() {
  fireEvent.click(await screen.findByRole("radio", { name: /an ai provider/i }));
}

describe("choosing who does the AI work", () => {
  it("starts on the agent, which needs no key", async () => {
    api.mockResolvedValueOnce(settings());
    show();
    expect(await screen.findByRole("radio", { name: /my ai agent/i })).toHaveAttribute("aria-checked", "true");
    expect(screen.queryByLabelText(/api key/i)).not.toBeInTheDocument();
    expect(screen.getByText(/claude mcp add --transport http swiftfit/)).toBeInTheDocument();
    expect(screen.getByText(/\/api\/v1/)).toBeInTheDocument();
  });

  it("records agent mode and moves on", async () => {
    const onSaved = vi.fn();
    api.mockResolvedValueOnce(settings()).mockResolvedValueOnce(settings({ mode: "agent" }));
    show(onSaved);
    fireEvent.click(await screen.findByRole("button", { name: /use my ai agent/i }));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api).toHaveBeenLastCalledWith("/api/settings/ai/mode", { method: "PUT", body: { mode: "agent" } });
  });

  it("opens on the provider form when a provider already works", async () => {
    api.mockResolvedValueOnce(
      settings({ ready: true, mode: "provider", active: { provider: "anthropic", strong_model: "claude-sonnet", fast_model: "" } }),
    );
    show();
    expect(await screen.findByText(/in use: anthropic/i)).toBeInTheDocument();
  });
});

describe("choosing a provider", () => {
  it("says plainly when nothing is set up, and will not save a hosted provider without a key", async () => {
    api.mockResolvedValueOnce(settings());
    show();
    await pickProvider();
    expect(await screen.findByText(/no ai provider is set up yet/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /check it works/i })).toBeDisabled();
  });

  it("saves a key and never sends a blank one over a saved key", async () => {
    const onSaved = vi.fn();
    api.mockResolvedValueOnce(settings()).mockResolvedValueOnce(settings({ ready: true }));
    show(onSaved);
    await pickProvider();

    fireEvent.change(await screen.findByLabelText(/api key/i), { target: { value: "sk-ant-test" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(api).toHaveBeenLastCalledWith("/api/settings/ai", {
      method: "PUT",
      body: { provider: "anthropic", api_key: "sk-ant-test", base_url: undefined, fast_model: undefined, strong_model: undefined },
    });
  });

  it("asks a local model for its address and name, not for a key", async () => {
    api.mockResolvedValueOnce(settings()).mockResolvedValueOnce(settings({ ready: true }));
    show();
    await pickProvider();

    fireEvent.change(await screen.findByLabelText("Provider"), { target: { value: "selfhost" } });
    expect(screen.queryByLabelText(/api key/i)).not.toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/server address/i), { target: { value: "http://localhost:11434/v1" } });
    fireEvent.change(screen.getByPlaceholderText("llama3.1:8b"), { target: { value: "llama3.1:8b" } });
    fireEvent.click(save);

    await waitFor(() =>
      expect(api).toHaveBeenLastCalledWith("/api/settings/ai", {
        method: "PUT",
        body: {
          provider: "selfhost",
          api_key: undefined,
          base_url: "http://localhost:11434/v1",
          fast_model: undefined,
          strong_model: "llama3.1:8b",
        },
      }),
    );
  });
});
