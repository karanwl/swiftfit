import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ResumeCanvas } from "@/components/tailor/resume-canvas";
import { emptyResume, type ResumeDraft } from "@/lib/resume-draft";

function draft(): ResumeDraft {
  return {
    ...emptyResume(),
    name: "Dana Reyes",
    contact: { email: "dana@example.com", phone: "", location: "", links: [] },
    experience: [
      { title: "Analyst", company: "Acme", location: "", dates: "2022–", subtitle: "", bullets: ["Did a thing"] },
    ],
  };
}

const layout = { section_order: [], hidden_sections: [] };

function renderCanvas(resume = draft(), onResumeChange = vi.fn(), onLayoutChange = vi.fn()) {
  render(
    <ResumeCanvas
      resume={resume}
      layout={layout}
      onResumeChange={onResumeChange}
      onLayoutChange={onLayoutChange}
    />,
  );
  return { onResumeChange, onLayoutChange };
}

describe("adding rows", () => {
  it("names the control for the thing it adds, not for the structure", () => {
    renderCanvas();
    // "+ entry" under Work Experience is accurate and says nothing.
    expect(screen.getByRole("button", { name: "+ role" })).toBeInTheDocument();
  });

  it("adds a role without touching anything else", () => {
    const { onResumeChange } = renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ role" }));
    const next = onResumeChange.mock.calls[0]![0] as ResumeDraft;
    expect(next.experience).toHaveLength(2);
    expect(next.name).toBe("Dana Reyes");
  });

  it("calls a certification a certification, not a bullet", () => {
    // Certifications ARE the list — there is no entry wrapped around them — so
    // the generic bullet label names the wrong thing under that heading.
    renderCanvas({ ...draft(), certifications: ["AWS SA"] });
    expect(screen.getByRole("button", { name: "+ certification" })).toBeInTheDocument();
  });
});

describe("adding a section", () => {
  it("stays out of the way until asked", () => {
    renderCanvas();
    expect(screen.getByRole("button", { name: "+ section" })).toBeInTheDocument();
    expect(screen.queryByLabelText("New section name")).not.toBeInTheDocument();
  });

  it("offers only the sections this resume does not have", () => {
    renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ section" }));
    expect(screen.getByRole("button", { name: "Education" })).toBeInTheDocument();
    // Work Experience is already in the document.
    expect(screen.queryByRole("button", { name: "Work Experience" })).not.toBeInTheDocument();
  });

  it("puts a new section in the layout, or it would not be drawn at all", () => {
    // A blank row is `printable: false`, and the derived order only lists
    // sections that print something — so naming it explicitly is the whole
    // reason the section appears.
    const { onResumeChange, onLayoutChange } = renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ section" }));
    fireEvent.click(screen.getByRole("button", { name: "Education" }));

    expect((onResumeChange.mock.calls[0]![0] as ResumeDraft).education).toHaveLength(1);
    expect(onLayoutChange.mock.calls[0]![0].section_order).toContain("education");
  });

  it("adds a named custom section", () => {
    const { onResumeChange, onLayoutChange } = renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ section" }));
    fireEvent.change(screen.getByLabelText("New section name"), {
      target: { value: "Publications" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    const next = onResumeChange.mock.calls[0]![0] as ResumeDraft;
    expect(next.extra_sections[0]!.title).toBe("Publications");
    expect(onLayoutChange.mock.calls[0]![0].section_order).toContain("extra:publications");
  });

  it("refuses an unnamed custom section rather than inventing a name", () => {
    const { onResumeChange } = renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ section" }));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(onResumeChange).not.toHaveBeenCalled();
  });
});

describe("the summary, which is not a list", () => {
  it("opens an empty paragraph instead of seeding placeholder prose", () => {
    // Seeding text would put words in the user's mouth that autosave would
    // store as theirs a second later.
    const { onResumeChange } = renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ section" }));
    fireEvent.click(screen.getByRole("button", { name: "Professional Summary" }));

    expect(onResumeChange).not.toHaveBeenCalled();
    expect(screen.getByText("Professional Summary")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Professional summary, click to edit/ })).toBeInTheDocument();
  });

  it("becomes a real section as soon as there is something in it", () => {
    const { onResumeChange, onLayoutChange } = renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "+ section" }));
    fireEvent.click(screen.getByRole("button", { name: "Professional Summary" }));
    fireEvent.click(screen.getByRole("button", { name: /Professional summary, click to edit/ }));
    const field = screen.getByRole("textbox", { name: "Professional summary" });
    fireEvent.change(field, { target: { value: "Ships things." } });
    fireEvent.blur(field);

    expect((onResumeChange.mock.calls[0]![0] as ResumeDraft).summary).toBe("Ships things.");
    expect(onLayoutChange.mock.calls[0]![0].section_order).toContain("summary");
  });
});

describe("renaming a custom section", () => {
  it("keeps the saved order pointing at it", () => {
    // The key is derived from the title on both sides, so a rename that does
    // not update the order sends the section to the bottom of the resume.
    const resume: ResumeDraft = {
      ...draft(),
      extra_sections: [
        { key: "extra:awards", title: "Awards", items: [{ heading: "Prize", subheading: "", dates: "2024", bullets: [] }] },
      ],
    };
    const onLayoutChange = vi.fn();
    render(
      <ResumeCanvas
        resume={resume}
        layout={{ section_order: ["extra:awards", "experience"], hidden_sections: [] }}
        onResumeChange={vi.fn()}
        onLayoutChange={onLayoutChange}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Awards section title, click to edit/ }));
    const field = screen.getByRole("textbox", { name: "Awards section title" });
    fireEvent.change(field, { target: { value: "Honours" } });
    fireEvent.blur(field);

    expect(onLayoutChange).toHaveBeenCalledWith(
      expect.objectContaining({ section_order: ["extra:honours", "experience"] }),
    );
  });
});
