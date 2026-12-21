import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ConnectedAssistantsSettings } from "@/components/settings/connected-assistants";
import { api } from "@/lib/api";

vi.mock("@/lib/api", () => ({ api: vi.fn(), apiBase: () => "" }));
const mocked = vi.mocked(api);
const permissions = ["profile:read", "profile:write", "applications:read"];
const listing = {
  mcp_url: "http://localhost:8000/mcp",
  permissions,
  connections: [{ id: "family-1", client_name: "Claude", connected_at: "2026-09-27T00:00:00Z",
    last_used_at: "", permissions: ["profile:read", "profile:write"] }],
};
function mount() {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <ConnectedAssistantsSettings />
  </QueryClientProvider>);
}
beforeEach(() => mocked.mockReset());

it("lists an assistant's current access and saves narrower permissions", async () => {
  mocked.mockImplementation(async (_path, options) => options?.method === "PUT" ? { permissions: ["profile:read"] } : listing);
  mount();
  expect(await screen.findByText("Claude")).toBeTruthy();
  expect(screen.getByText(/2 of 3 permissions allowed/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Change access" }));
  fireEvent.click(screen.getByLabelText("Change your resume and preferences"));
  fireEvent.click(screen.getByRole("button", { name: "Save access" }));
  await waitFor(() => expect(mocked).toHaveBeenCalledWith(
    "/api/connect/assistant/connections/family-1/permissions",
    { method: "PUT", body: { permissions: ["profile:read"] } },
  ));
});

it("allows pausing every action and provides a disconnect control", async () => {
  mocked.mockResolvedValue(listing);
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Change access" }));
  expect(screen.getByText(/Turn everything off to pause access/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Disconnect" })).toBeTruthy();
});

it("summarises access by area, not by permission string", async () => {
  mocked.mockResolvedValue(listing);
  mount();
  const access = await screen.findByLabelText("Claude access");
  expect(within(access).getByText(/Profile & resume/)).toBeTruthy();
  expect(within(access).getByText(/view, change/)).toBeTruthy();
  // Applications is offered by the server but not granted to this assistant.
  expect(within(access).queryByText(/Applications/)).toBeNull();
  expect(screen.getByText("Active")).toBeTruthy();
  expect(screen.queryByText(/profile:read/)).toBeNull();
});

it("shows a paused assistant as paused, and can pause or restore everything", async () => {
  const paused = { ...listing, connections: [{ ...listing.connections[0], permissions: [] }] };
  mocked.mockResolvedValue(paused);
  mount();
  expect(await screen.findByText("Paused")).toBeTruthy();
  expect(screen.getByText("No actions allowed")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Change access" }));
  const save = screen.getByRole("button", { name: "Save access" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true); // nothing changed yet
  fireEvent.click(screen.getByRole("button", { name: "Allow everything" }));
  expect(save.disabled).toBe(false);
  fireEvent.click(save);
  await waitFor(() => expect(mocked).toHaveBeenCalledWith(
    "/api/connect/assistant/connections/family-1/permissions",
    { method: "PUT", body: { permissions } },
  ));
});

it("walks a first-time visitor through connecting, with the address to copy", async () => {
  mocked.mockResolvedValue({ ...listing, connections: [] });
  mount();
  expect(await screen.findByText("http://localhost:8000/mcp")).toBeTruthy();
  expect(screen.getByText("Add a custom connector")).toBeTruthy();
  expect(screen.getByText("No assistants connected yet.")).toBeTruthy();
});

it("offers to connect another assistant once one is connected", async () => {
  mocked.mockResolvedValue(listing);
  mount();
  expect(await screen.findByText("Connect another assistant")).toBeTruthy();
});

it("promises nothing the lite product cannot do", async () => {
  mocked.mockResolvedValue(listing);
  const { container } = mount();
  await screen.findByText("Claude");
  expect(container.textContent).not.toMatch(/find jobs|search your jobs|Agent access|API key/i);
});
