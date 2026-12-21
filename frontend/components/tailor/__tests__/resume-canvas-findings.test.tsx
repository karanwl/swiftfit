import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ResumeCanvas } from "@/components/tailor/resume-canvas";
import { findingsByRef, type Finding } from "@/lib/resume-findings";
import { emptyResume, type ResumeDraft } from "@/lib/resume-draft";

















function draft(): ResumeDraft {
  return {
    ...emptyResume(),
    name: "Dana Reyes",
    contact: { email: "dana@example.com", phone: "", location: "", links: [] },
    experience: [
      {
        title: "Analyst",
        company: "Acme",
        location: "Toronto",
        dates: "2022–",
        subtitle: "",
        bullets: [
          "Documented business processes to support consistency",
          "Cut invoice handling from six days to two",
        ],
      },
    ],
  };
}

const layout = { section_order: [], hidden_sections: [] };

const FINDING: Finding = {
  ref: ["experience", 0, "bullets", 0],
  kind: "interchangeable",
  label: "Could be anyone's",
  detail: "No number, and nothing named",
};

function renderWithFindings(findings: Finding[] = [FINDING]) {
  return render(
    <ResumeCanvas
      resume={draft()}
      layout={layout}
      onResumeChange={() => {}}
      onLayoutChange={() => {}}
      findings={findingsByRef(findings)}
    />,
  );
}

describe("bullet findings", () => {
  it("draws nothing at all when no findings are passed", () => {
    render(
      <ResumeCanvas
        resume={draft()}
        layout={layout}
        onResumeChange={() => {}}
        onLayoutChange={() => {}}
      />,
    );
    expect(screen.queryByRole("button", { name: /could be anyone/i })).toBeNull();
  });

  it("marks the bullet the finding names, and only that one", () => {
    renderWithFindings();
    const markers = screen.getAllByRole("button", { name: /could be anyone/i });
    expect(markers).toHaveLength(1);
    // The accessible name carries the row, so a screen reader hears which
    // bullet is flagged rather than an undifferentiated "!".
    expect(markers[0]).toHaveAccessibleName(/bullet 1/i);
  });

  it("keeps the note closed until it is asked for, then shows what to fix", () => {
    renderWithFindings();
    expect(screen.queryByText(/no number, and nothing named/i)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /could be anyone/i }));
    expect(screen.getByText(/no number, and nothing named/i)).toBeInTheDocument();
  });

  it("marks the note as editor chrome so the page estimate does not move", () => {
    const { container } = renderWithFindings();
    fireEvent.click(screen.getByRole("button", { name: /could be anyone/i }));
    const note = screen.getByText(/no number, and nothing named/i).closest("[data-editor-chrome]");
    expect(note).not.toBeNull();
    expect(container.querySelectorAll("[data-editor-chrome]").length).toBeGreaterThan(0);
  });

  it("leaves a bullet with no finding unmarked", () => {
    renderWithFindings();
    // The second bullet states a before and an after; nothing is said about it.
    expect(screen.getAllByRole("button", { name: /could be anyone/i })).toHaveLength(1);
  });
});
