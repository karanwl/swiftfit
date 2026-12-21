import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ResumeStep } from "@/components/onboarding/resume-step";
import type { ResumeDraft } from "@/lib/resume-draft";















const DRAFT: ResumeDraft = {
  name: "Ada Lovelace",
  contact: { email: "ada@example.com", phone: "", location: "", links: [] },
  summary: "Analyst and mathematician.",
  skills_section_title: "Technical Skills",
  skills: [],
  experience: [
    {
      title: "Senior Engineer",
      company: "Babbage Ltd",
      location: "London",
      dates: "2021-2024",
      subtitle: "",
      bullets: ["Shipped the difference engine"],
    },
  ],
  education: [],
  certifications: [],
  additional_sections: [],
  extra_sections: [],
};

const DRAFT_KEY = "swiftfit_tool_resume_draft";

function seedDraft() {
  window.localStorage.setItem(
    DRAFT_KEY,
    JSON.stringify({ resume: DRAFT, layout: {}, savedAt: Date.now() }),
  );
}

function show(node: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  window.localStorage.clear();
  vi.restoreAllMocks();
});

afterEach(() => {
  window.localStorage.clear();
  vi.unstubAllGlobals();
});

describe("the free editor's handoff into onboarding", () => {
  it("says nothing about a draft when there isn't one", () => {
    show(<ResumeStep onParsed={vi.fn()} onSkip={vi.fn()} alreadyDone={false} />);
    expect(screen.queryByText(/resume you built in the editor/i)).not.toBeInTheDocument();
    expect(screen.getByText(/drag your resume here/i)).toBeInTheDocument();
  });

  it("offers the draft rather than adopting it", async () => {
    seedDraft();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    show(<ResumeStep onParsed={vi.fn()} onSkip={vi.fn()} alreadyDone={false} />);

    expect(await screen.findByText(/resume you built in the editor/i)).toBeInTheDocument();
    // OFFERED, NEVER ASSUMED. The draft may be an experiment, a friend's
    // resume, or a version since abandoned — none of them things to install as
    // somebody's profile without asking.
    expect(fetchMock).not.toHaveBeenCalled();
    // And the normal upload is still right there for whoever wants it.
    expect(screen.getByText(/drag your resume here/i)).toBeInTheDocument();
  });

  it("claims the draft and clears it from this browser", async () => {
    seedDraft();
    const onParsed = vi.fn();
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ resume: DRAFT, onboarding: { next_step: "titles" } }));
    vi.stubGlobal("fetch", fetchMock);

    show(<ResumeStep onParsed={onParsed} onSkip={vi.fn()} alreadyDone={false} />);
    fireEvent.click(await screen.findByRole("button", { name: "Use it" }));

    // The claimed draft goes through the evidence interview before the step
    // exits; leaving it is what hands the result up.
    fireEvent.click(await screen.findByRole("button", { name: /continue|skip for now/i }));
    await waitFor(() => expect(onParsed).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/api/workspace/resume/claim");
    expect(JSON.parse(init.body as string).resume.name).toBe("Ada Lovelace");
    // It lives in an account now. A second copy here is a stale document
    // waiting to be offered again on the next visit.
    await waitFor(() => expect(window.localStorage.getItem(DRAFT_KEY)).toBeNull());
  });

  it("keeps the draft when the claim fails", async () => {
    seedDraft();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "nope" }, 500)));

    show(<ResumeStep onParsed={vi.fn()} onSkip={vi.fn()} alreadyDone={false} />);
    fireEvent.click(await screen.findByRole("button", { name: "Use it" }));

    // Clearing before the response returned would lose the work outright.
    await waitFor(() => expect(screen.getByText(/drag your resume here/i)).toBeInTheDocument());
    expect(window.localStorage.getItem(DRAFT_KEY)).not.toBeNull();
  });

  it("folds the offer away on a 409 rather than pressing it", async () => {
    // 409 means this account already HAS a resume — the draft is from an
    // earlier visit and adopting it would overwrite weeks of tailoring. The
    // server refuses; the step must not keep asking.
    seedDraft();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "You already have a resume saved." }, 409)),
    );

    show(<ResumeStep onParsed={vi.fn()} onSkip={vi.fn()} alreadyDone={false} />);
    fireEvent.click(await screen.findByRole("button", { name: "Use it" }));

    await waitFor(() =>
      expect(screen.queryByText(/resume you built in the editor/i)).not.toBeInTheDocument(),
    );
    expect(screen.getByText(/drag your resume here/i)).toBeInTheDocument();
  });

  it("does not offer a draft to an account that already has a resume", async () => {
    seedDraft();
    show(<ResumeStep onParsed={vi.fn()} onSkip={vi.fn()} alreadyDone />);
    await waitFor(() =>
      expect(screen.getByText(/already have a resume saved/i)).toBeInTheDocument(),
    );
    expect(screen.queryByText(/resume you built in the editor/i)).not.toBeInTheDocument();
  });
});
