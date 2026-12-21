import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { Collapsible } from "@/components/ui/layout";

describe("Collapsible", () => {
  it("is closed on arrival", () => {
    const { container } = render(
      <Collapsible title="Processes" summary="1 stalled">
        <p>inside</p>
      </Collapsible>,
    );

    expect(container.querySelector("details")).not.toHaveAttribute("open");
  });

  it("still shows its summary while shut", () => {
    render(
      <Collapsible title="Processes" summary="1 stalled · 2 running">
        <p>inside</p>
      </Collapsible>,
    );

    expect(screen.getByText("1 stalled · 2 running")).toBeInTheDocument();
  });

  it("keeps its content in the document while closed", () => {
    render(
      <Collapsible title="Provider keys">
        <p>anthropic</p>
      </Collapsible>,
    );

    expect(screen.getByText("anthropic")).toBeInTheDocument();
  });

  it("opens when a caller says it should", () => {
    const { container } = render(
      <Collapsible title="Activity" defaultOpen>
        <p>inside</p>
      </Collapsible>,
    );

    expect(container.querySelector("details")).toHaveAttribute("open");
  });
});
