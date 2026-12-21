import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ConnectGuide } from "@/components/connect/connect-guide";
import { connectorCommand, connectorJson, connectorUrl } from "@/lib/connector";

// The connector is served by the same process as the page, so its address is
// the page's own origin.
const ORIGIN = window.location.origin;
const CONNECTOR_URL = connectorUrl(ORIGIN);

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>{children}</a>
  ),
}));

describe("the connector setup page", () => {
  it("states this server's own address in a field a person can select", async () => {
    render(<ConnectGuide />);
    const field = screen.getByLabelText("Connector address") as HTMLInputElement;
    await waitFor(() => expect(field.value).toBe(CONNECTOR_URL));
    expect(field.readOnly).toBe(true);
  });

  it("copies the address", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.assign(navigator, { clipboard: { writeText } });
    render(<ConnectGuide />);

    await waitFor(() =>
      expect((screen.getByLabelText("Connector address") as HTMLInputElement).value).toBe(CONNECTOR_URL),
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(CONNECTOR_URL));
  });

  it("gives the steps in three lines and names no assistant in them", () => {
    render(<ConnectGuide />);
    const steps = screen.getAllByRole("listitem");
    expect(steps).toHaveLength(3);
    for (const step of steps) {
      expect(step.textContent).not.toMatch(/claude|chatgpt|openai|anthropic|gemini|copilot/i);
    }
  });

  it("offers the config file and command shapes for hosts that want them", async () => {
    render(<ConnectGuide />);
    expect(screen.getByText(/mcpServers/)).toBeInTheDocument();
    expect(await screen.findByText(connectorCommand(ORIGIN))).toBeInTheDocument();
    expect(connectorJson(ORIGIN)).toContain(CONNECTOR_URL);
    expect(connectorCommand(ORIGIN)).toContain(CONNECTOR_URL);
  });
});
