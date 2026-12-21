import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResumeCard } from "@/components/settings/resume-card";

















const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

function stored() {
  return {
    resume: {
      name: "Dana Reyes",
      contact: { email: "dana@example.com", phone: "", location: "", links: [] },
      summary: "",
      skills_section_title: "Technical Skills",
      skills: [],
      experience: [
        { title: "Analyst", company: "Acme", location: "", dates: "2022–", subtitle: "", bullets: ["a", "b"] },
      ],
      education: [],
      certifications: [],
      additional_sections: [],
      extra_sections: [],
    },
    layout: { section_order: [], hidden_sections: [] },
    can_undo: false,
    needs_import: false,
  };
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ResumeCard />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.mockReset();
});

describe("the settings resume card", () => {
  it("states what is stored and links to the editor rather than drawing it", async () => {
    api.mockImplementation(() => Promise.resolve(stored()));
    show();

    expect(await screen.findByText("Dana Reyes")).toBeInTheDocument();
    // Counted from the document itself, so an upload that landed short is
    // visible as such rather than as a reassuring "saved".
    expect(screen.getByText("one role and 2 bullets")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open editor" })).toHaveAttribute(
      "href",
      "/resume-editor/edit",
    );
    // The canvas would bring these with it.
    expect(screen.queryByText("Work Experience")).not.toBeInTheDocument();
    // And the drop zone stays behind "Replace": a permanent one under a stored
    // resume is an invitation to overwrite it by accident.
    expect(screen.queryByText("Drag your resume here")).not.toBeInTheDocument();
  });

  it("parses an upload directly, with no chat turn in between", async () => {
    api.mockImplementation((path: string) => {
      if (path === "/api/workspace/resume") return Promise.resolve({ ...stored(), resume: null });
      if (path === "/api/workspace/resume-file") {
        return Promise.resolve({ text: "resume text ".repeat(30), filename: "resume.pdf" });
      }
      return Promise.resolve({ ...stored(), onboarding: { steps: [] } });
    });
    const { container } = show();

    expect(await screen.findByText("Drag your resume here")).toBeInTheDocument();

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["fake pdf"], "resume.pdf", { type: "application/pdf" })] },
    });

    // `/resume/upload`, NOT `/onboarding/resume`. The two differ in what they
    // leave behind: the onboarding route runs the matching parse and clears the
    // structured document, so the editor afterwards shows a floor with no
    // summary and no contact line — the "that isn't the resume I uploaded" bug.
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/resume/upload",
        expect.objectContaining({
          method: "POST",
          body: expect.objectContaining({ resume_text: expect.stringContaining("resume text") }),
        }),
      ),
    );
    expect(api).not.toHaveBeenCalledWith("/api/workspace/turn", expect.anything());
    expect(api).not.toHaveBeenCalledWith("/api/workspace/onboarding/resume", expect.anything());
  });








  it("shows the uploaded resume without waiting for a refetch", async () => {
    const uploaded = {
      ...stored(),
      resume: { ...stored().resume, name: "Grace Hopper" },
    };
    api.mockImplementation((path: string) => {
      if (path === "/api/workspace/resume") return Promise.resolve({ ...stored(), resume: null });
      if (path === "/api/workspace/resume-file") {
        return Promise.resolve({ text: "resume text ".repeat(30), filename: "resume.pdf" });
      }
      if (path === "/api/workspace/resume/upload") return Promise.resolve(uploaded);
      return Promise.resolve({});
    });
    const { container } = show();
    await screen.findByText("Drag your resume here");

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [new File(["fake pdf"], "resume.pdf", { type: "application/pdf" })] },
    });

    expect(await screen.findByText("Grace Hopper")).toBeInTheDocument();
  });
});
