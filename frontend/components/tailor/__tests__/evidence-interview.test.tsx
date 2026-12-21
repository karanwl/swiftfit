/* THE EVIDENCE INTERVIEW asks for facts only the candidate has, and rewrites
   with what they say. These hold the surface to its promises: it is always
   leavable, only answered lines are sent, what changed is shown — and, since it
   asks one line at a time, that the sequence moves and keeps what it was given. */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { EvidenceInterview } from "@/components/tailor/evidence-interview";
import { evidenceHeadline } from "@/lib/resume-evidence";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

const QUESTIONS = {
  bullets: 6,
  proof: 2,
  questions: [
    {
      id: "q0",
      ref: ["experience", 0, "bullets", 1],
      bullet: "Coordinated daily inbound and outbound transportation across sites.",
      kind: "interchangeable",
      label: "Could be anyone's",
      where: "Operations Coordinator — Northgate Building Supplies",
      question: "How many deliveries a day did that cover, and across how many sites?",
    },
    {
      id: "q1",
      ref: ["experience", 0, "bullets", 2],
      bullet: "Reconciled warehouse counts, delivery records, and ERP data.",
      kind: "no_proof",
      label: "Says what you did, not what changed",
      where: "Operations Coordinator — Northgate Building Supplies",
      question: "How often did you reconcile them, and what did it catch?",
    },
  ],
};

const STATE = {
  resume: { name: "Sam" },
  layout: { section_order: [], hidden_sections: [] },
  can_undo: false,
  needs_import: false,
};

function show(onDone = vi.fn(), surface: "welcome" | "settings" = "welcome") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <EvidenceInterview surface={surface} onDone={onDone} />
    </QueryClientProvider>,
  );
  return onDone;
}

const next = () => fireEvent.click(screen.getByRole("button", { name: "Next" }));

beforeEach(() => {
  api.mockReset();
});

describe("the evidence interview", () => {
  it("asks once on mount and can be left while it is still asking", async () => {
    let resolve: (value: unknown) => void = () => {};
    api.mockImplementation(() => new Promise((r) => (resolve = r)));
    const onDone = show();

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/workspace/resume/evidence/questions", { method: "POST" }),
    );
    fireEvent.click(screen.getByRole("button", { name: /skip for now/i }));
    expect(onDone).toHaveBeenCalledWith(null);
    resolve(QUESTIONS);
  });

  it("asks one line at a time, under its role, with the count of them", async () => {
    // These were cards stacked in a column: the count of them was the first
    // thing read and each question was the third, and a line already answered
    // stayed on screen next to the one being asked.
    api.mockResolvedValue(QUESTIONS);
    show();

    expect(await screen.findByText(/Coordinated daily inbound/)).toBeInTheDocument();
    expect(screen.getByText(/Northgate Building Supplies/)).toBeInTheDocument();
    expect(screen.getByLabelText(/How many deliveries a day/)).toBeInTheDocument();
    expect(screen.getByText("Question 1 of 2")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Question 1 of 2" })).toBeInTheDocument();

    // The framing belongs to the first line only, not to every line.
    expect(screen.getByText(/2 of 6 bullets state a number/)).toBeInTheDocument();

    // The second line is not on the page at all.
    expect(screen.queryByText(/Reconciled warehouse counts/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/How often did you reconcile/)).not.toBeInTheDocument();
  });

  it("advances to the next line, drops the framing, and keeps what was typed", async () => {
    api.mockResolvedValue(QUESTIONS);
    show();

    fireEvent.change(await screen.findByLabelText(/How many deliveries a day/), {
      target: { value: "about 40 a day across 3 sites" },
    });
    next();

    expect(screen.getByText(/Reconciled warehouse counts/)).toBeInTheDocument();
    expect(screen.queryByText(/Coordinated daily inbound/)).not.toBeInTheDocument();
    expect(screen.getByText("Question 2 of 2")).toBeInTheDocument();
    // The framing is for the first line; repeating it is the page flow this
    // replaced.
    expect(screen.queryByText(/2 of 6 bullets state a number/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText(/How many deliveries a day/)).toHaveValue(
      "about 40 a day across 3 sites",
    );
  });

  it("moves focus to the question that arrives", async () => {
    api.mockResolvedValue(QUESTIONS);
    show();

    await screen.findByText(/Coordinated daily inbound/);
    next();

    expect(screen.getByText(/How often did you reconcile/)).toHaveFocus();
  });

  it("does not offer the rewrite until the last line, and cannot send nothing", async () => {
    api.mockResolvedValue(QUESTIONS);
    show();

    await screen.findByText(/Coordinated daily inbound/);
    // On the first line the primary moves the sequence on, so it is never a
    // dead control waiting for an answer.
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /strengthen these lines/i })).not.toBeInTheDocument();

    next();
    expect(screen.getByRole("button", { name: /strengthen these lines/i })).toBeDisabled();
  });

  it("sends only the answered lines, then shows what changed", async () => {
    api.mockImplementation((path: string) => {
      if (path.endsWith("/questions")) return Promise.resolve(QUESTIONS);
      return Promise.resolve({
        ...STATE,
        applied: [
          {
            ref: ["experience", 0, "bullets", 1],
            before: "Coordinated daily inbound and outbound transportation across sites.",
            after: "Coordinated about 40 inbound and outbound deliveries a day across 3 sites.",
            proof: true,
          },
        ],
        before: { bullets: 6, proof: 2 },
        after: { bullets: 6, proof: 3 },
      });
    });
    const onDone = show();

    fireEvent.change(await screen.findByLabelText(/How many deliveries a day/), {
      target: { value: "about 40 a day across 3 sites" },
    });
    expect(screen.getByText("1 of 2 answered.")).toBeInTheDocument();
    next();
    // The second line was never answered, so it is not in the payload.
    fireEvent.click(screen.getByRole("button", { name: /strengthen these lines/i }));

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/resume/evidence/answers",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    const call = api.mock.calls.find(([path]) => String(path).endsWith("/answers"));
    const body = (call?.[1] as { body: { answers: unknown[]; surface: string } }).body;
    expect(body.surface).toBe("welcome");
    expect(body.answers).toEqual([
      {
        ref: ["experience", 0, "bullets", 1],
        question: "How many deliveries a day did that cover, and across how many sites?",
        answer: "about 40 a day across 3 sites",
      },
    ]);

    expect(
      await screen.findByText(/1 line strengthened — 3 of 6 bullets now carry evidence, up from 2/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Coordinated about 40 inbound/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /continue/i }));
    expect(onDone).toHaveBeenCalledWith(expect.objectContaining({ applied: expect.any(Array) }));
  });

  it("lets one answer be submitted without walking the rest", async () => {
    // Sequentially asking must not cost clicks: the API takes the whole set, so
    // a person who answered the first line is done whenever they say so.
    api.mockImplementation((path: string) => {
      if (path.endsWith("/questions")) return Promise.resolve(QUESTIONS);
      return Promise.resolve({
        ...STATE,
        applied: [],
        before: { bullets: 6, proof: 2 },
        after: { bullets: 6, proof: 2 },
      });
    });
    show();

    fireEvent.change(await screen.findByLabelText(/How many deliveries a day/), {
      target: { value: "about 40 a day" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /strengthen the lines i've answered/i }),
    );

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/resume/evidence/answers",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    const call = api.mock.calls.find(([path]) => String(path).endsWith("/answers"));
    expect((call?.[1] as { body: { answers: unknown[] } }).body.answers).toHaveLength(1);
  });

  it("offers a plain Continue when there is nothing to ask", async () => {
    api.mockResolvedValue({ bullets: 4, proof: 4, questions: [] });
    const onDone = show();
    fireEvent.click(await screen.findByRole("button", { name: /continue/i }));
    expect(onDone).toHaveBeenCalledWith(null);
  });

  it("is leavable when the questions cannot be fetched", async () => {
    api.mockRejectedValue(new Error("503"));
    const onDone = show();
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: /skip for now/i }));
    expect(onDone).toHaveBeenCalledWith(null);
  });
});

describe("the headline", () => {
  it("counts lines and reports the proof before and after", () => {
    expect(
      evidenceHeadline({ applied: [{}, {}] as never, before: { bullets: 10, proof: 3 }, after: { bullets: 10, proof: 5 } }),
    ).toBe("2 lines strengthened — 5 of 10 bullets now carry evidence, up from 3.");
    expect(
      evidenceHeadline({ applied: [], before: { bullets: 10, proof: 3 }, after: { bullets: 10, proof: 3 } }),
    ).toMatch(/Nothing changed/);
  });
});
