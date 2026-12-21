import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ResumeCanvas, type SectionLayout } from "@/components/tailor/resume-canvas";
import { emptyResume, type ResumeDraft } from "@/lib/resume-draft";

// HEADLINES: the line under the name (`target_title`) and the italic line
// under a job or project (`subtitle`). Every renderer already prints them; the
// editor is where a person adds, changes and removes them while tailoring.

function draft(): ResumeDraft {
  return {
    ...emptyResume(),
    name: "Dana Reyes",
    contact: { email: "dana@example.com", phone: "", location: "Toronto", links: [] },
    experience: [
      { title: "Analyst", company: "Acme", location: "Toronto", dates: "2022", subtitle: "", bullets: ["Did a thing"] },
    ],
    additional_sections: [
      { heading: "Projects", items: [{ title: "Route planner", subtitle: "", dates: "2021", bullets: ["Built it"] }] },
    ],
  };
}

const layout: SectionLayout = { section_order: ["experience", "projects"], hidden_sections: [] };

// A stateful host, so an edit is drawn back the way the Tailor page draws it.
function Host({ initial, onChange }: { initial: ResumeDraft; onChange?: (next: ResumeDraft) => void }) {
  const [resume, setResume] = useState(initial);
  return (
    <ResumeCanvas
      resume={resume}
      layout={layout}
      onResumeChange={(next) => {
        setResume(next);
        onChange?.(next);
      }}
      onLayoutChange={() => {}}
    />
  );
}

function documentText(container: HTMLElement): string {
  const content = container.querySelector("[data-resume-content]")!.cloneNode(true) as HTMLElement;
  for (const chrome of content.querySelectorAll("[data-editor-chrome]")) chrome.remove();
  return content.textContent ?? "";
}

describe("headline under the name", () => {
  it("adds one from the canvas, ahead of the contact line", () => {
    const onChange = vi.fn();
    const { container } = render(<Host initial={draft()} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: "Add a headline under your name" }));
    const input = screen.getByLabelText("Headline under your name");
    expect(input).toHaveFocus();
    fireEvent.change(input, { target: { value: "  Operations analyst  " } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ target_title: "Operations analyst" }));
    expect(container.querySelector("header")!.textContent).toMatch(/Dana Reyes.*Operations analyst.*dana@example.com/);
    expect(screen.queryByRole("button", { name: "Add a headline under your name" })).toBeNull();
  });

  it("writes nothing when the new line is left empty, and offers it again", () => {
    const onChange = vi.fn();
    render(<Host initial={draft()} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: "Add a headline under your name" }));
    fireEvent.keyDown(screen.getByLabelText("Headline under your name"), { key: "Escape" });

    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Add a headline under your name" })).toBeInTheDocument();
  });

  it("brings the + back once an existing headline is cleared", () => {
    render(<Host initial={{ ...draft(), target_title: "Data Engineer" }} />);
    expect(screen.queryByRole("button", { name: "Add a headline under your name" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Headline under your name, click to edit/ }));
    const input = screen.getByLabelText("Headline under your name");
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(screen.getByRole("button", { name: "Add a headline under your name" })).toBeInTheDocument();
  });
});

describe("headline under a job or project", () => {
  it("adds a job headline as the entry's subtitle line", () => {
    const onChange = vi.fn();
    const { container } = render(<Host initial={draft()} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: "Add a headline under Analyst" }));
    const input = screen.getByLabelText("Headline under Analyst");
    fireEvent.change(input, { target: { value: "Led the pricing desk" } });
    fireEvent.blur(input);

    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ experience: [expect.objectContaining({ subtitle: "Led the pricing desk" })] }),
    );
    // Printed with the location it joins, the way the PDF sets it.
    expect(documentText(container)).toMatch(/Toronto\s*-\s*Led the pricing desk/);
    // And from here it is edited in place, like every other field.
    expect(screen.getByRole("button", { name: /Analyst headline, click to edit/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a headline under Analyst" })).toBeNull();
  });

  it("adds a project headline", () => {
    const onChange = vi.fn();
    render(<Host initial={draft()} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: "Add a headline under Route planner" }));
    const input = screen.getByLabelText("Headline under Route planner");
    fireEvent.change(input, { target: { value: "Open-source logistics tool" } });
    fireEvent.keyDown(input, { key: "Enter" });

    const last = onChange.mock.calls.at(-1)![0] as ResumeDraft;
    expect(last.additional_sections[0]!.items[0]!.subtitle).toBe("Open-source logistics tool");
  });

  it("changes an existing headline while tailoring", () => {
    const onChange = vi.fn();
    const withHeadline = draft();
    withHeadline.experience[0]!.subtitle = "Pricing desk";
    render(<Host initial={withHeadline} onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: /Analyst headline, click to edit/ }));
    const input = screen.getByLabelText("Analyst headline");
    fireEvent.change(input, { target: { value: "Pricing and forecasting desk" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ experience: [expect.objectContaining({ subtitle: "Pricing and forecasting desk" })] }),
    );
  });

  it("draws no stray dash for an entry with a location and no headline", () => {
    const { container } = render(<Host initial={draft()} />);
    expect(documentText(container)).not.toMatch(/Toronto\s*-/);
  });

  it("keeps the + controls out of the measured document", () => {
    render(<Host initial={draft()} />);
    // In flow beside "+ bullet", so they must be chrome the page count skips.
    for (const button of screen.getAllByRole("button", { name: /^Add a headline under (Analyst|Route planner)$/ })) {
      expect(button.closest("[data-editor-chrome]"), "an in-flow + headline must be chrome").not.toBeNull();
    }
    // Out of flow beside the name, so it adds no height to subtract — and
    // marking it chrome would subtract a height it never contributed.
    const nameButton = screen.getByRole("button", { name: "Add a headline under your name" });
    expect(nameButton.parentElement!.className).toMatch(/\babsolute\b/);
  });
});
