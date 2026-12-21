import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { BaseResumeEditor } from "@/components/settings/base-resume";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

function state(overrides: Record<string, unknown> = {}) {
  return {
    resume: {
      name: "Dana Reyes",
      contact: { email: "dana@example.com", phone: "", location: "", links: [] },
      summary: "",
      skills_section_title: "Technical Skills",
      skills: [],
      experience: [
        { title: "Analyst", company: "Acme", location: "", dates: "2022–", subtitle: "", bullets: ["Did a thing"] },
      ],
      education: [],
      certifications: [],
      additional_sections: [],
      extra_sections: [],
    },
    layout: { section_order: [], hidden_sections: [] },
    can_undo: false,
    needs_import: false,
    ...overrides,
  };
}

function serve(overrides: Record<string, unknown> = {}) {
  api.mockImplementation((path: string, init?: { method?: string }) => {
    if (path === "/api/workspace/resume" && (!init || init.method !== "PUT")) {
      return Promise.resolve(state(overrides));
    }
    return Promise.resolve(state(overrides));
  });
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <BaseResumeEditor />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.useRealTimers();
  api.mockReset();
});

describe("the base resume editor", () => {
  it("draws the resume as a document, not as a form", async () => {
    serve();
    show();
    expect(await screen.findByText("Work Experience")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Your name, click to edit/ })).toBeInTheDocument();
  });

  it("says nothing is outstanding before anything is touched", async () => {
    serve();
    show();
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("does not save a document it merely loaded", async () => {
    // The response re-enters local state through the sync effect. Without a
    // baseline claimed up front that arrival looks like an edit, and the editor
    // saves itself forever.
    vi.useFakeTimers();
    serve();
    show();
    await vi.waitFor(() => expect(api).toHaveBeenCalled());
    vi.advanceTimersByTime(5000);
    expect(api.mock.calls.filter(([, init]) => init?.method === "PUT")).toHaveLength(0);
    vi.useRealTimers();
  });

  it("autosaves an edit rather than asking for a Save press", async () => {
    serve();
    show();
    fireEvent.click(await screen.findByRole("button", { name: /Your name, click to edit/ }));
    const field = screen.getByRole("textbox", { name: "Your name" });
    fireEvent.change(field, { target: { value: "Dana R. Reyes" } });
    fireEvent.blur(field);

    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    await waitFor(
      () => {
        const saves = api.mock.calls.filter(([path, init]) =>
          path === "/api/workspace/resume" && init?.method === "PUT",
        );
        expect(saves).toHaveLength(1);
        expect((saves[0]![1] as { body: { resume: { name: string } } }).body.resume.name)
          .toBe("Dana R. Reyes");
      },
      { timeout: 3000 },
    );
  });

  it("offers to recover what the matching parse never kept", async () => {
    // The rows hold roles, skills and dates. The summary and contact line are
    // still in the uploaded text and nothing has read them.
    serve({ needs_import: true });
    show();
    const recover = await screen.findByRole("button", { name: "Recover the full resume" });
    fireEvent.click(recover);
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/workspace/resume/import", { method: "POST" }),
    );
  });

  it("does not offer the recovery once it has been done", async () => {
    serve();
    show();
    await screen.findByText("Work Experience");
    expect(screen.queryByRole("button", { name: "Recover the full resume" })).not.toBeInTheDocument();
  });

  it("offers undo only while the slot holds something", async () => {
    serve();
    show();
    await screen.findByText("Work Experience");
    expect(screen.queryByRole("button", { name: "Undo last deletion" })).not.toBeInTheDocument();

    api.mockReset();
    serve({ can_undo: true });
    show();
    const undo = await screen.findByRole("button", { name: "Undo last deletion" });
    fireEvent.click(undo);
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/workspace/resume/undo", { method: "POST" }),
    );
  });

  it("says so rather than drawing an empty page when there is no resume", async () => {
    api.mockResolvedValue({
      resume: null,
      layout: { section_order: [], hidden_sections: [] },
      can_undo: false,
      needs_import: false,
    });
    show();
    expect(await screen.findByText("No resume yet")).toBeInTheDocument();
  });
});
