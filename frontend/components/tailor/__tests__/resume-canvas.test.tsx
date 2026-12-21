import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ResumeCanvas } from "@/components/tailor/resume-canvas";
import { emptyResume, type ResumeDraft } from "@/lib/resume-draft";

function draftWithTwoJobs(): ResumeDraft {
  return {
    ...draft(),
    experience: [
      { title: "Analyst", company: "Acme", location: "Toronto", dates: "2022–", subtitle: "", bullets: [] },
      { title: "Associate", company: "Beta", location: "Ottawa", dates: "2020–22", subtitle: "", bullets: [] },
    ],
    education: [
      { degree: "BSc", school: "UofT", location: "Toronto", dates: "2019", bullets: [] },
    ],
  };
}

function draft(): ResumeDraft {
  return {
    ...emptyResume(),
    name: "Dana Reyes",
    contact: { email: "dana@example.com", phone: "", location: "Toronto", links: [] },
    summary: "Ships things.",
    skills: [{ label: "Languages", items: ["Python", "SQL"] }],
    experience: [
      { title: "Analyst", company: "Acme", location: "Toronto", dates: "2022–", subtitle: "", bullets: ["Did a thing"] },
    ],
  };
}

const layout = { section_order: [], hidden_sections: [] };

describe("the document surface", () => {
  it("shows the tailored job title ahead of email and lets the user edit it", () => {
    const onResumeChange = vi.fn();
    const { container } = render(<ResumeCanvas resume={{ ...draft(), target_title: "Data Engineer" }} layout={layout} onResumeChange={onResumeChange} onLayoutChange={() => {}} />);
    const header = container.querySelector("header")!;
    expect(header.textContent).toMatch(/Dana Reyes.*Data Engineer.*dana@example.com/);
    fireEvent.click(screen.getByRole("button", { name: /Headline under your name, click to edit/ }));
    const input = screen.getByLabelText("Headline under your name");
    fireEvent.change(input, { target: { value: "Senior Data Engineer" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(onResumeChange).toHaveBeenCalledWith(expect.objectContaining({ target_title: "Senior Data Engineer" }));
  });
  it("renders every populated section when no layout has been stored", () => {
    render(<ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}} onLayoutChange={() => {}} />);

    expect(screen.getByText("Professional Summary")).toBeInTheDocument();
    expect(screen.getByText("Work Experience")).toBeInTheDocument();
    expect(screen.getByText("Technical Skills")).toBeInTheDocument();
  });

  it("leaves out sections with nothing in them", () => {
    // An empty section is a heading and a rule with no content — it reads as a
    // bug in the PDF.
    render(<ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}} onLayoutChange={() => {}} />);
    expect(screen.queryByText("Education")).toBeNull();
    expect(screen.queryByText("Certifications")).toBeNull();
  });

  it("turns a click on text into an editable field and commits on Enter", () => {
    const onResumeChange = vi.fn();
    render(<ResumeCanvas resume={draft()} layout={layout} onResumeChange={onResumeChange} onLayoutChange={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /Your name, click to edit/ }));
    const input = screen.getByLabelText("Your name");
    fireEvent.change(input, { target: { value: "Dana R." } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(onResumeChange).toHaveBeenCalledWith(expect.objectContaining({ name: "Dana R." }));
  });

  it("abandons an edit on Escape without touching the draft", () => {
    const onResumeChange = vi.fn();
    render(<ResumeCanvas resume={draft()} layout={layout} onResumeChange={onResumeChange} onLayoutChange={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /Your name, click to edit/ }));
    const input = screen.getByLabelText("Your name");
    fireEvent.change(input, { target: { value: "wrong" } });
    fireEvent.keyDown(input, { key: "Escape" });

    expect(onResumeChange).not.toHaveBeenCalled();
  });

  it("hides a section without deleting its content", () => {
    const onLayoutChange = vi.fn();
    render(
      <ResumeCanvas
        resume={draft()}
        layout={{ section_order: ["summary", "experience"], hidden_sections: [] }}
        onResumeChange={() => {}}
        onLayoutChange={onLayoutChange}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Hide summary" }));
    expect(onLayoutChange).toHaveBeenCalledWith(
      expect.objectContaining({ hidden_sections: ["summary"] }),
    );
  });

  it("keeps layout fields it does not own", () => {
    // Narrowing the layout type here would silently drop margins and font size
    // on every reorder or hide.
    const onLayoutChange = vi.fn();
    render(
      <ResumeCanvas
        resume={draft()}
        layout={{ section_order: ["summary"], hidden_sections: [], font_size_pt: 11, margin_vertical_in: 0.7 }}
        onResumeChange={() => {}}
        onLayoutChange={onLayoutChange}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Hide summary" }));
    expect(onLayoutChange).toHaveBeenCalledWith(
      expect.objectContaining({ font_size_pt: 11, margin_vertical_in: 0.7 }),
    );
  });

  it("offers a drag handle per section for pointer and touch reordering", () => {
    render(
      <ResumeCanvas
        resume={draft()}
        layout={{ section_order: ["summary", "experience"], hidden_sections: [] }}
        onResumeChange={() => {}}
        onLayoutChange={() => {}}
      />,
    );
    expect(screen.getByRole("button", { name: "Reorder summary" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reorder experience" })).toBeInTheDocument();
  });

  it("deletes a bullet by emptying it", () => {
    const onResumeChange = vi.fn();
    render(<ResumeCanvas resume={draft()} layout={layout} onResumeChange={onResumeChange} onLayoutChange={() => {}} />);

    fireEvent.click(screen.getByRole("button", { name: /Analyst bullet 1, click to edit/ }));
    const field = screen.getByLabelText("Analyst bullet 1");
    fireEvent.change(field, { target: { value: "   " } });
    fireEvent.blur(field);

    expect(onResumeChange).toHaveBeenCalledWith(
      expect.objectContaining({ experience: [expect.objectContaining({ bullets: [] })] }),
    );
  });
});

describe("adding to the document", () => {






  it("adds the first bullet to a job that has none", () => {
    const onResumeChange = vi.fn();
    const bare = {
      ...draft(),
      experience: [{ title: "Analyst", company: "Acme", location: "", dates: "2022", subtitle: "", bullets: [] }],
    };
    render(
      <ResumeCanvas resume={bare} layout={{ section_order: ["experience"], hidden_sections: [] }}
        onResumeChange={onResumeChange} onLayoutChange={() => {}} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "+ bullet" }));
    expect(onResumeChange).toHaveBeenCalledWith(
      expect.objectContaining({ experience: [expect.objectContaining({ bullets: [""] })] }),
    );
  });

  it("keeps a bullet it has just added, before anything is typed into it", () => {
    // The plan drops blank lines from the PDF. It must not drop them from the
    // editor, or "+ bullet" adds a row that vanishes on the next render.
    const withBlank = {
      ...draft(),
      experience: [{ title: "Analyst", company: "Acme", location: "", dates: "", subtitle: "", bullets: ["Did a thing", ""] }],
    };
    render(
      <ResumeCanvas resume={withBlank} layout={{ section_order: ["experience"], hidden_sections: [] }}
        onResumeChange={() => {}} onLayoutChange={() => {}} />,
    );
    expect(screen.getByRole("button", { name: /Analyst bullet 2, click to edit/ })).toBeInTheDocument();
  });

  it("adds a skill group", () => {
    const onResumeChange = vi.fn();
    render(<ResumeCanvas resume={draft()} layout={{ section_order: ["skills"], hidden_sections: [] }}
      onResumeChange={onResumeChange} onLayoutChange={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: "+ skill group" }));
    expect(onResumeChange).toHaveBeenCalledWith(
      expect.objectContaining({ skills: [...draft().skills, { label: "", items: [] }] }),
    );
  });
});

describe("real page length", () => {







  it("sizes the page from the layout, not from fixed defaults", () => {
    const { container } = render(
      <ResumeCanvas
        resume={draft()}
        layout={{
          section_order: ["summary"],
          hidden_sections: [],
          margin_vertical_in: 0.8,
          margin_horizontal_in: 0.9,
          font_size_pt: 12,
          line_spacing: 1.15,
        }}
        onResumeChange={() => {}}
        onLayoutChange={() => {}}
      />,
    );
    const page = container.querySelector("article") as HTMLElement;
    expect(page.style.paddingTop).toBe("0.8in");
    expect(page.style.paddingLeft).toBe("0.9in");
    expect(page.style.fontSize).toBe("12pt");
    // Leading is the template's 1.2 multiplied by the user's spacing.
    expect(page.style.lineHeight).toBe(String(1.2 * 1.15));
  });

  it("falls back to the template's own metrics when the layout omits them", () => {
    const { container } = render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}} onLayoutChange={() => {}} />,
    );
    const page = container.querySelector("article") as HTMLElement;
    // Shorthand collapses when both axes match, so assert the axes.
    expect(page.style.paddingTop).toBe("0.5in");
    expect(page.style.paddingLeft).toBe("0.5in");
    expect(page.style.fontSize).toBe("10pt");
  });

  it("says how long the resume is, and that the number is an estimate", () => {
    render(<ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}} onLayoutChange={() => {}} />);
    expect(screen.getByText("Fits one page")).toBeInTheDocument();
    // HTML does not break lines where LaTeX does. Saying so is the difference
    // between a helpful estimate and a wrong promise.
    expect(screen.getByText(/Estimated. Compile the PDF for the exact break/)).toBeInTheDocument();
  });
});


describe("rearranging entries inside a section", () => {





  it("offers a reorder and a remove control per entry, named for the entry", () => {
    render(
      <ResumeCanvas
        resume={draftWithTwoJobs()}
        layout={{ section_order: ["experience", "education"], hidden_sections: [] }}
        onResumeChange={() => {}}
        onLayoutChange={() => {}}
      />,
    );
    expect(screen.getByRole("button", { name: "Reorder Analyst" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reorder Associate" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove Analyst" })).toBeInTheDocument();
    // Entries and sections both have handles; the entry's is named for the
    // entry so the two are never confused by a screen reader.
    expect(screen.getByRole("button", { name: "Reorder experience" })).toBeInTheDocument();
  });

  it("removes one entry without touching its neighbours", () => {
    const onResumeChange = vi.fn();
    render(
      <ResumeCanvas
        resume={draftWithTwoJobs()}
        layout={{ section_order: ["experience"], hidden_sections: [] }}
        onResumeChange={onResumeChange}
        onLayoutChange={() => {}}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Remove Analyst" }));
    expect(onResumeChange).toHaveBeenCalledWith(
      expect.objectContaining({
        experience: [expect.objectContaining({ title: "Associate" })],
      }),
    );
  });

  it("falls back to a positional label when an entry has no title yet", () => {
    const bare = { ...draft(), experience: [{ title: "", company: "", location: "", dates: "", subtitle: "", bullets: [] }] };
    render(
      <ResumeCanvas
        resume={bare}
        layout={{ section_order: ["experience"], hidden_sections: [] }}
        onResumeChange={() => {}}
        onLayoutChange={() => {}}
      />,
    );
    expect(screen.getByRole("button", { name: "Reorder role 1" })).toBeInTheDocument();
  });
});


describe("rearranging and deleting bullets", () => {







  function withThreeBullets(): ResumeDraft {
    return {
      ...draft(),
      experience: [
        {
          title: "Analyst", company: "Acme", location: "Toronto", dates: "2022–", subtitle: "",
          bullets: ["Built the pipeline", "Ran the numbers", "Wrote the memo"],
        },
      ],
    };
  }

  const experienceOnly = { section_order: ["experience"], hidden_sections: [] };

  it("offers a reorder and a remove control per bullet, named for its entry", () => {
    render(
      <ResumeCanvas resume={withThreeBullets()} layout={experienceOnly}
        onResumeChange={() => {}} onLayoutChange={() => {}} />,
    );
    // The same name the editable line carries, so a screen reader reads the
    // handle, the × and the text as three things about one bullet.
    expect(screen.getByRole("button", { name: "Reorder Analyst bullet 1" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove Analyst bullet 3" })).toBeInTheDocument();
    // And never confused with the controls for the job that holds them.
    expect(screen.getByRole("button", { name: "Reorder Analyst" })).toBeInTheDocument();
  });

  it("removes the bullet that was pressed, and only that one", () => {
    const onResumeChange = vi.fn();
    render(
      <ResumeCanvas resume={withThreeBullets()} layout={experienceOnly}
        onResumeChange={onResumeChange} onLayoutChange={() => {}} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Remove Analyst bullet 2" }));
    expect(onResumeChange).toHaveBeenCalledWith(
      expect.objectContaining({
        experience: [expect.objectContaining({ bullets: ["Built the pipeline", "Wrote the memo"] })],
      }),
    );
  });

  it("gives certifications the same controls, though no entry wraps them", () => {
    // Certifications are one list with nothing around it — the section's only
    // group has no `ref`, so it is not itself sortable. Its LINES still are,
    // and reordering them is most of what that section is for.
    const certified = { ...draft(), certifications: ["AWS SAA", "PMP"] };
    const onResumeChange = vi.fn();
    render(
      <ResumeCanvas resume={certified} layout={{ section_order: ["certifications"], hidden_sections: [] }}
        onResumeChange={onResumeChange} onLayoutChange={() => {}} />,
    );

    expect(screen.getByRole("button", { name: "Reorder Certifications bullet 1" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove Certifications bullet 1" }));
    expect(onResumeChange).toHaveBeenCalledWith(
      expect.objectContaining({ certifications: ["PMP"] }),
    );
  });

  it("keeps the controls out of the document's flow", () => {
    // The page count subtracts what is marked `data-editor-chrome` and nothing
    // else, so an IN-FLOW control per bullet would be measured as resume
    // content — two glyphs a line, on every bullet of every job. Absolute
    // positioning is what makes the mark unnecessary; asserting it here is
    // cheaper than the compile that would otherwise catch it.
    const { container } = render(
      <ResumeCanvas resume={withThreeBullets()} layout={experienceOnly}
        onResumeChange={() => {}} onLayoutChange={() => {}} />,
    );
    const handle = screen.getByRole("button", { name: "Reorder Analyst bullet 1" });
    expect(handle.parentElement?.className).toContain("absolute");
    expect(container.querySelector("[data-editor-chrome] [aria-label='Reorder Analyst bullet 1']")).toBeNull();
  });
});

describe("taking a removal back", () => {









  function Harness({ initial }: { initial: ResumeDraft }) {
    const [resume, setResume] = useState(initial);
    return (
      <ResumeCanvas
        resume={resume}
        layout={{ section_order: ["experience"], hidden_sections: [] }}
        onResumeChange={setResume}
        onLayoutChange={() => {}}
      />
    );
  }

  function threeBullets(): ResumeDraft {
    return {
      ...draft(),
      experience: [
        {
          title: "Analyst", company: "Acme", location: "", dates: "2022", subtitle: "",
          bullets: ["Built the pipeline", "Ran the numbers", "Wrote the memo"],
        },
      ],
    };
  }

  function bulletTexts(): string[] {
    return screen
      .getAllByRole("button", { name: /Analyst bullet \d+, click to edit/ })
      .map((node) => node.textContent ?? "");
  }

  it("puts a removed bullet back where it was", () => {
    render(<Harness initial={threeBullets()} />);

    fireEvent.click(screen.getByRole("button", { name: "Remove Analyst bullet 2" }));
    expect(bulletTexts()).toEqual(["Built the pipeline", "Wrote the memo"]);

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    // BACK IN ITS PLACE, not appended: the draft is restored wholesale rather
    // than the text being re-added, so order survives too.
    expect(bulletTexts()).toEqual(["Built the pipeline", "Ran the numbers", "Wrote the memo"]);
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("offers the same undo for a whole entry", () => {
    // A job is a worse thing to lose than a line, and it is removed by the
    // same size of control.
    render(<Harness initial={draftWithTwoJobs()} />);

    fireEvent.click(screen.getByRole("button", { name: "Remove Analyst" }));
    expect(screen.getByText("Removed Analyst.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByRole("button", { name: "Reorder Analyst" })).toBeInTheDocument();
  });

  it("retires the offer as soon as anything else is edited", () => {
    // The saved draft is the one from BEFORE the removal, so restoring it
    // after later edits would throw those edits away. The offer is tied to the
    // exact draft the removal produced and nothing else.
    render(<Harness initial={threeBullets()} />);

    fireEvent.click(screen.getByRole("button", { name: "Remove Analyst bullet 2" }));
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Analyst bullet 1, click to edit/ }));
    const field = screen.getByRole("textbox", { name: "Analyst bullet 1" });
    fireEvent.change(field, { target: { value: "Rebuilt the pipeline" } });
    fireEvent.blur(field);

    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });
});










describe("the page budget", () => {
  const overBudget = {
    estimatedPages: 1.134,
    pageCount: 2,
    pageBudget: 1,
    overBudget: true,
  };

  it("says what was asked for when the document runs past it", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}} {...overBudget} />,
    );
    expect(screen.getByText("2 pages")).toBeInTheDocument();
    expect(screen.getByText(/You asked for one page/)).toBeInTheDocument();
  });

  it("offers the way back, and it is one press", () => {
    const onFitToBudget = vi.fn();
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}} {...overBudget} onFitToBudget={onFitToBudget} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Fit to one page" }));
    expect(onFitToBudget).toHaveBeenCalledOnce();
  });

  it("says nothing when the document is inside its budget", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        estimatedPages={0.82} pageCount={1} pageBudget={1} overBudget={false}
        onFitToBudget={() => {}} />,
    );
    expect(screen.queryByText(/You asked for/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Fit to/ })).not.toBeInTheDocument();
  });

  it("names the short page and points at the one thing that can fill it", () => {
    // A page the fitter already opened to its roomiest and could still only
    // take to 85%. Every pass had tried; the missing facts are the
    // candidate's to add, and no margin buys them.
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        estimatedPages={0.85} pageCount={1} pageBudget={1} overBudget={false} underFilled />,
    );
    expect(
      screen.getByText("Still fills 85% of the page with the margins already opened."),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Strengthen the weak lines" })).toHaveAttribute("href", "/settings");
    expect(screen.queryByText(/Estimated\. Compile/)).not.toBeInTheDocument();
  });

  it("does not call a fitted page short", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        estimatedPages={0.97} pageCount={1} pageBudget={1} overBudget={false} underFilled={false} />,
    );
    expect(screen.queryByText(/Still fills \d+%/)).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Strengthen/ })).not.toBeInTheDocument();
  });

  it("does not call an unsaved edit short either", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        estimatedPages={0.77} pageCount={1} pageBudget={1} underFilled pendingEdit />,
    );
    expect(screen.queryByText(/Still fills \d+%/)).not.toBeInTheDocument();
    expect(screen.getByText(/Unsaved edit/)).toBeInTheDocument();
  });

  it("holds its tongue while an edit is still unsaved", () => {
    // The server's count is for slightly different content, so calling the
    // document over-length would be a claim about a document that no longer
    // exists — and the fix button would fit the wrong one.
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}} {...overBudget} pendingEdit onFitToBudget={() => {}} />,
    );
    expect(screen.queryByText(/You asked for/)).not.toBeInTheDocument();
    expect(screen.getByText(/Unsaved edit/)).toBeInTheDocument();
  });
});

// `page_verdict` renders the document and reads the page tree back. When the
// API sends those measurements the caption must report them and stop calling
// its own exact count an estimate; when it does not — a run stored before the
// verdict existed, or an unsaved edit — the legacy estimate caption stands.
describe("the measured page verdict", () => {
  it("reports the measured fill and stops calling it an estimate", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        measuredPages={1} pageCount={1} pageBudget={1}
        lastPageFillRatio={0.97} densitySatisfied />,
    );
    expect(screen.getByText("Fits one page")).toBeInTheDocument();
    expect(screen.getByText("97% of the last page")).toBeInTheDocument();
    expect(screen.getByText(/Measured from the rendered PDF/)).toBeInTheDocument();
    expect(screen.queryByText(/Estimated\. Compile/)).not.toBeInTheDocument();
  });

  it("names the fill of the final page on a measured two-pager", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        measuredPages={2} pageCount={2} pageBudget={2}
        lastPageFillRatio={0.62} densitySatisfied />,
    );
    expect(screen.getByText("2 pages")).toBeInTheDocument();
    expect(screen.getByText("62% of the last page")).toBeInTheDocument();
  });

  it("uses the measured fill on a short page rather than the summed estimate", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        measuredPages={1} pageCount={1} pageBudget={1}
        lastPageFillRatio={0.58} estimatedPages={0.61} densitySatisfied={false} underFilled />,
    );
    expect(screen.getByText(/Still fills 58% of the page/)).toBeInTheDocument();
  });

  it("keeps the estimate caption for a run stored before measurement existed", () => {
    render(
      <ResumeCanvas resume={draft()} layout={layout} onResumeChange={() => {}}
        onLayoutChange={() => {}}
        estimatedPages={0.98} pageCount={1} pageBudget={1} overBudget={false} />,
    );
    expect(screen.queryByText("98% of the last page")).not.toBeInTheDocument();
    expect(screen.getByText(/Estimated\. Compile the PDF for the exact break/)).toBeInTheDocument();
    expect(screen.getByText("0.98 pages")).toBeInTheDocument();
  });
});
