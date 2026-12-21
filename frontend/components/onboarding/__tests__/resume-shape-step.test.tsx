import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { ResumeShapeStep } from "../resume-shape-step";
import type { ResumeShape } from "@/lib/resume-shape";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

const OPTIONS = {
  sections: [
    { key: "summary", label: "Summary", required: false },
    { key: "skills", label: "Skills", depth: true, hint: "Grouped tools and methods" },
    { key: "experience", label: "Work experience", required: true },
    { key: "projects", label: "Projects", depth: true, hint: "Evidence your jobs do not prove" },
  ],
  depths: [{ value: "standard", label: "Standard", hint: "" }],
  required_sections: ["experience"],
  pages: [
    { value: 1, label: "One page", hint: "The default almost everywhere" },
    { value: 2, label: "Two pages", hint: "Longer histories" },
  ],
  // Exactly what `/api/workspace/resume-shape` serves: the server's own bounds.
  layout: [
    { key: "font_size_pt", label: "Text size", suffix: "pt", min: 9.5, max: 14, step: 0.25, default: 10 },
    { key: "margin_vertical_in", label: "Top/bottom margin", suffix: "in", min: 0.3, max: 0.5, step: 0.01, default: 0.5 },
    { key: "margin_horizontal_in", label: "Left/right margin", suffix: "in", min: 0.3, max: 0.5, step: 0.01, default: 0.5 },
    { key: "line_spacing", label: "Line spacing", suffix: "×", min: 0.95, max: 1.15, step: 0.01, default: 1 },
  ],
  // Which sections take a count, and the bounds each accepts. Frozen with the
  // backend: skills/experience start at 1, projects at 0 (a zero cap omits the
  // section), and all three top out at 8.
  entry_limits: [
    { key: "skills", label: "Skill groups", min: 1, max: 8 },
    { key: "experience", label: "Work roles", min: 1, max: 8 },
    { key: "projects", label: "Projects", min: 0, max: 8 },
  ],
} as unknown as Parameters<typeof ResumeShapeStep>[0]["options"];

function shape(mode: ResumeShape["mode"], max_pages = 1): ResumeShape {
  return {
    mode,
    max_pages,
    sections: [
      { key: "summary", enabled: true, depth: "standard", max_entries: null },
      { key: "skills", enabled: true, depth: "standard", max_entries: null },
      { key: "experience", enabled: true, depth: "standard", max_entries: null },
      { key: "projects", enabled: true, depth: "standard", max_entries: null },
    ],
  } as ResumeShape;
}

/** The shape a server response would return for a stored count. */
function capped(mode: ResumeShape["mode"], key: string, max_entries: number | null): ResumeShape {
  const next = shape(mode);
  next.sections = next.sections.map((section) =>
    section.key === key ? { ...section, max_entries } : section,
  );
  return next;
}

function Harness({
  initial,
  options = OPTIONS,
}: {
  initial: ResumeShape;
  options?: Parameters<typeof ResumeShapeStep>[0]["options"];
}) {
  const [value, setValue] = useState(initial);
  return (
    <ResumeShapeStep shape={value} options={options} onChange={setValue} onSaved={() => {}} inSettings />
  );
}

function show(
  initial: ResumeShape,
  options: Parameters<typeof ResumeShapeStep>[0]["options"] = OPTIONS,
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Harness initial={initial} options={options} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.mockReset();
  api.mockResolvedValue({ pages: 0.9, estimated_pages: 0.9, sections: [] });
});

describe("Resume shape: headline", () => {
  it("defaults to title and skills, and saves the skills-only choice separately", async () => {
    show(shape("auto"));
    expect(screen.getByRole("radio", { name: /Job title \+ key skills/ })).toBeChecked();
    expect(screen.getByRole("radio", { name: /Job title only/ })).not.toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: /Key skills only/ }));
    expect(screen.getByRole("radio", { name: /Key skills only/ })).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/workspace/resume-shape", expect.objectContaining({
      method: "PUT", body: expect.objectContaining({ headline_mode: "skills_only" }),
    })));
    api.mockClear();
    fireEvent.click(screen.getByRole("radio", { name: /My headline/ }));
    const save = screen.getByRole("button", { name: "Continue" });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByRole("textbox", { name: /Headline for every tailored resume/ }), {
      target: { value: "Operations and reporting specialist" },
    });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/workspace/resume-shape", expect.objectContaining({
      method: "PUT", body: expect.objectContaining({
        headline_mode: "custom", custom_headline: "Operations and reporting specialist",
      }),
    })));
    fireEvent.click(screen.getByRole("radio", { name: /No headline/ }));
    expect(screen.queryByRole("textbox", { name: /Headline for every tailored resume/ })).toBeNull();
  });

  it("puts headlines under jobs and projects by default, and switches each off on its own", async () => {
    show(shape("auto"));
    const jobs = screen.getByRole("checkbox", { name: "Under each job" });
    const projects = screen.getByRole("checkbox", { name: "Under each project" });
    expect(jobs).toBeChecked();
    expect(projects).toBeChecked();

    fireEvent.click(projects);
    expect(projects).not.toBeChecked();
    expect(jobs).toBeChecked();

    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/workspace/resume-shape", expect.objectContaining({
      method: "PUT", body: expect.objectContaining({ entry_headlines: { projects: false } }),
    })));
  });
});

describe("Resume shape: page length", () => {
  // Auto mode hands the writer the sections and depth; it used to also force
  // one page, so a person with a two-page history could not get the second
  // page without taking on every section control.
  it("is the user's choice in auto mode too, and the copy follows it", () => {
    show(shape("auto"));
    // A ceiling, not a fill: the writer stops when the evidence does, so the
    // copy may not promise a full page.
    expect(screen.getByText(/up to one page/)).toBeTruthy();
    expect(screen.queryByText(/full page/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Two pages/ }));
    expect(screen.getByRole("button", { name: /Two pages/ }).getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText(/up to 2 pages/)).toBeTruthy();
  });

  it("is still offered in custom mode", () => {
    show(shape("custom", 2));
    expect(screen.getByRole("button", { name: /Two pages/ }).getAttribute("aria-pressed")).toBe("true");
  });

  it("is not offered before a mode is chosen", () => {
    show(shape(""));
    expect(screen.queryByRole("button", { name: /Two pages/ })).toBeNull();
  });
});

describe("Resume shape: saved typography", () => {
  // The four numbers are page geometry, and the writer has to know them while
  // it plans rather than after the page is written. They are saved here, so
  // every control has to show what it will save AND what the renderer will
  // fall back to, or "I never touched this" is something the reader infers.
  it("offers every saved control against its served bounds, showing the default", () => {
    show(shape("auto"));

    for (const label of ["Text size", "Top/bottom margin", "Left/right margin", "Line spacing"]) {
      const slider = screen.getByRole("slider", { name: label }) as HTMLInputElement;
      expect(slider).toBeTruthy();
      expect(slider.getAttribute("step")).toBeTruthy();
    }
    expect(screen.getByRole("slider", { name: "Text size" }).getAttribute("min")).toBe("9.5");
    expect(screen.getByRole("slider", { name: "Text size" }).getAttribute("max")).toBe("14");
    expect(screen.getByRole("slider", { name: "Line spacing" }).getAttribute("max")).toBe("1.15");

    // The defaults are on screen, not implied by an empty control.
    expect(screen.getByText("10pt")).toBeTruthy();
    expect(screen.getByText("Default 10pt")).toBeTruthy();
    expect(screen.getAllByText("Default 0.5in").length).toBe(2);
    expect(screen.getByText("Default 1×")).toBeTruthy();
    // Nothing moved, so there is nothing to reset.
    expect(screen.queryByRole("button", { name: "Reset to defaults" })).toBeNull();
  });

  it("shows a saved value in place of the default, and resets it", () => {
    show({ ...shape("custom"), layout: { margin_vertical_in: 0.35, line_spacing: 1.1 } });

    expect(
      (screen.getByRole("slider", { name: "Top/bottom margin" }) as HTMLInputElement).value,
    ).toBe("0.35");
    expect(screen.getByText("0.35in")).toBeTruthy();
    // A field the reader never set still shows the renderer's default.
    expect((screen.getByRole("slider", { name: "Text size" }) as HTMLInputElement).value).toBe("10");

    fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(
      (screen.getByRole("slider", { name: "Top/bottom margin" }) as HTMLInputElement).value,
    ).toBe("0.5");
    expect((screen.getByRole("slider", { name: "Line spacing" }) as HTMLInputElement).value).toBe("1");
  });

  it("carries the moved number into the shape that gets saved", async () => {
    show(shape("auto"));

    fireEvent.change(screen.getByRole("slider", { name: "Left/right margin" }), {
      target: { value: "0.4" },
    });
    expect(screen.getByText("0.4in")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      const saved = api.mock.calls.find(([, init]) => init?.method === "PUT");
      expect(saved).toBeTruthy();
      expect(saved?.[1].body.layout).toEqual({ margin_horizontal_in: 0.4 });
    });
  });
});

describe("Resume shape: entry counts", () => {
  function savedBody() {
    const saved = api.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(saved).toBeTruthy();
    return saved?.[1].body as ResumeShape;
  }

  // A cap is an instruction to the writer in custom mode only; the server
  // preserves the stored number in auto but ignores it. Drawing the control in
  // auto would offer a choice that does nothing.
  it("is not offered while the app decides", () => {
    show(shape("auto"));
    expect(screen.queryByRole("group", { name: "Maximum work roles" })).toBeNull();
    expect(screen.queryByRole("button", { name: "No cap" })).toBeNull();
  });

  it("offers every served number and the dynamic state in custom mode", () => {
    show(shape("custom"));

    const roles = screen.getByRole("group", { name: "Maximum work roles" });
    expect(within(roles).getByRole("button", { name: "At most 1" })).toBeTruthy();
    expect(within(roles).getByRole("button", { name: "At most 8" })).toBeTruthy();
    // Nothing is capped until the reader says so.
    expect(within(roles).getByRole("button", { name: "No cap" }).getAttribute("aria-pressed")).toBe(
      "true",
    );

    // The projects minimum is 0 — a zero cap is a real instruction (the section
    // is dropped), not an empty control.
    const projects = screen.getByRole("group", { name: "Maximum projects" });
    expect(within(projects).getByRole("button", { name: "At most 0" })).toBeTruthy();
    expect(within(projects).queryByRole("button", { name: "At most 9" })).toBeNull();

    // A section the vocabulary does not name draws no count control at all.
    expect(screen.queryByRole("group", { name: "Maximum summary" })).toBeNull();
  });

  it("sets a ceiling and clears it back to dynamic", () => {
    show(shape("custom"));
    const projects = screen.getByRole("group", { name: "Maximum projects" });

    fireEvent.click(within(projects).getByRole("button", { name: "At most 2" }));
    expect(
      within(projects).getByRole("button", { name: "At most 2" }).getAttribute("aria-pressed"),
    ).toBe("true");
    expect(
      within(projects).getByRole("button", { name: "No cap" }).getAttribute("aria-pressed"),
    ).toBe("false");

    fireEvent.click(within(projects).getByRole("button", { name: "No cap" }));
    expect(
      within(projects).getByRole("button", { name: "No cap" }).getAttribute("aria-pressed"),
    ).toBe("true");
    expect(
      within(projects).getByRole("button", { name: "At most 2" }).getAttribute("aria-pressed"),
    ).toBe("false");
  });

  it("carries the chosen ceiling into the saved shape", async () => {
    show(shape("custom"));
    const skills = screen.getByRole("group", { name: "Maximum skill groups" });
    fireEvent.click(within(skills).getByRole("button", { name: "At most 4" }));

    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      const body = savedBody();
      const section = body.sections.find((entry) => entry.key === "skills");
      expect(section?.max_entries).toBe(4);
    });
  });

  // Revisit: the GET response echoes the stored number, and the control has to
  // render it as the selection rather than starting at "No cap".
  it("shows a persisted ceiling on revisit", () => {
    show(capped("custom", "experience", 3));
    const roles = screen.getByRole("group", { name: "Maximum work roles" });
    expect(within(roles).getByRole("button", { name: "At most 3" }).getAttribute("aria-pressed")).toBe(
      "true",
    );
    expect(within(roles).getByRole("button", { name: "No cap" }).getAttribute("aria-pressed")).toBe(
      "false",
    );
  });

  // The picker can only emit legal numbers, but a stored preference can arrive
  // from before the bounds moved. Reconcile it to the served ceiling instead of
  // putting a value in play the server would clamp or drop.
  it("reconciles a stored count outside the served bounds before it can be saved", async () => {
    show(capped("custom", "projects", 99));
    const projects = screen.getByRole("group", { name: "Maximum projects" });
    expect(
      within(projects).getByRole("button", { name: "At most 8" }).getAttribute("aria-pressed"),
    ).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      const section = savedBody().sections.find((entry) => entry.key === "projects");
      expect(section?.max_entries).toBe(8);
    });
  });

  it("rounds a stored fraction to an integer the server will keep", async () => {
    show(capped("custom", "skills", 3.6));
    const skills = screen.getByRole("group", { name: "Maximum skill groups" });
    expect(
      within(skills).getByRole("button", { name: "At most 4" }).getAttribute("aria-pressed"),
    ).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => {
      const section = savedBody().sections.find((entry) => entry.key === "skills");
      expect(section?.max_entries).toBe(4);
    });
  });

  it("keeps a stored ceiling when the mode is auto, and says it is ignored", () => {
    show(capped("auto", "experience", 3));
    expect(screen.queryByRole("group", { name: "Maximum work roles" })).toBeNull();
    expect(screen.getByText(/kept but ignored while the app decides/)).toBeTruthy();
  });

  it("says nothing about caps in auto when none are stored", () => {
    show(shape("auto"));
    expect(screen.queryByText(/kept but ignored while the app decides/)).toBeNull();
  });

  // No local fallback vocabulary: a response that does not name the sections
  // that take a cap gets no count controls, because numbers drawn here could
  // not be honoured by a server that never served them.
  it("draws no count control when the response serves no vocabulary", () => {
    const { entry_limits: _drop, ...withoutVocabulary } = OPTIONS;
    show(shape("custom"), withoutVocabulary as Parameters<typeof ResumeShapeStep>[0]["options"]);
    expect(screen.queryByRole("group", { name: /^Maximum / })).toBeNull();
    expect(screen.queryByText(/A ceiling, not a target/)).toBeNull();
  });

  it("draws no count control for a section that is switched off", () => {
    const stored = capped("custom", "projects", 2);
    stored.sections = stored.sections.map((section) =>
      section.key === "projects" ? { ...section, enabled: false } : section,
    );
    show(stored);
    expect(screen.queryByRole("group", { name: "Maximum projects" })).toBeNull();
  });

  it("says what a zero cap does on the sections that allow it", () => {
    show(shape("custom"));
    const projects = screen.getByRole("group", { name: "Maximum projects" });
    expect(screen.queryByText("Nothing from this section")).toBeNull();

    fireEvent.click(within(projects).getByRole("button", { name: "At most 0" }));
    expect(screen.getByText("Nothing from this section")).toBeTruthy();
  });
});
