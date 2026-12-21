import { useState } from "react";
import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { PageMetrics, type LayoutState } from "@/components/tailor/layout-panel";











function fitted(): LayoutState {
  return {
    section_order: [],
    hidden_sections: [],
    // What the server resolved and drew — a tightened margin for a document
    // that needed it.
    margin_vertical_in: 0.43,
    margin_horizontal_in: 0.43,
    font_size_pt: 10,
    line_spacing: 1,
    pins: {},
    fitted: { margin_vertical_in: 0.43, margin_horizontal_in: 0.43, font_size_pt: 10, line_spacing: 1 },
  };
}

function Harness({ initial, onState }: { initial: LayoutState; onState: (next: LayoutState) => void }) {
  const [layout, setLayout] = useState(initial);
  return (
    <PageMetrics
      layout={layout}
      onChange={(next) => {
        setLayout(next);
        onState(next);
      }}
    />
  );
}

describe("the page metrics panel", () => {
  it("pins only the slider that moved", () => {
    let latest: LayoutState | undefined;
    render(<Harness initial={fitted()} onState={(next) => (latest = next)} />);

    fireEvent.change(screen.getByLabelText(/Text size/), { target: { value: "11" } });

    expect(latest?.pins).toEqual({ font_size_pt: 11 });
    expect(latest?.font_size_pt).toBe(11);
    // The three the reader did not touch stay derived, so they keep adapting
    // as the document changes length.
    expect(latest?.margin_vertical_in).toBe(0.43);
  });

  it("offers the fitted value back, and releasing restores it", () => {
    let latest: LayoutState | undefined;
    const pinned = {
      ...fitted(),
      margin_vertical_in: 0.9,
      pins: { margin_vertical_in: 0.9 },
    };
    render(<Harness initial={pinned} onState={(next) => (latest = next)} />);

    fireEvent.click(screen.getByRole("button", { name: /fitted 0.43in/ }));

    expect(latest?.pins).toEqual({});
    expect(latest?.margin_vertical_in).toBe(0.43);
  });

  it("says nothing about numbers the reader has not pinned", () => {
    render(<Harness initial={fitted()} onState={() => {}} />);

    // A reset control on an underived number would be a control that does
    // nothing, and there is no pin to explain.
    expect(screen.queryByRole("button", { name: /fitted/ })).not.toBeInTheDocument();
  });

  it("works with no fitter behind it, for the public editor", () => {
    // The public tool posts its layout with the document — there is no server
    // fit to compare against, so a pin has nothing to offer back and the panel
    // must not promise one.
    let latest: LayoutState | undefined;
    const stateless: LayoutState = {
      section_order: [], hidden_sections: [],
      margin_vertical_in: 0.5, margin_horizontal_in: 0.5, font_size_pt: 10, line_spacing: 1,
    };
    render(<Harness initial={stateless} onState={(next) => (latest = next)} />);

    fireEvent.change(screen.getByLabelText(/Line spacing/), { target: { value: "1.15" } });

    expect(latest?.line_spacing).toBe(1.15);
    expect(screen.queryByRole("button", { name: /fitted/ })).not.toBeInTheDocument();
  });
});
