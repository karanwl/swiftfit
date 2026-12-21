import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ApplicationsPage from "../page";

// ROOM TO RENDER A REGISTER'S WORTH OF PAGE UNDER LOAD.
//
// Measured on the production box (6 cores, Node 24, this file run alone): its
// slowest single test — "makes the whole row open the posting" — takes 3.2
// SECONDS, because every test renders the whole register and polls for an
// async row. The deploy gate runs all 112 files in parallel on that same box,
// and at the 5000ms default the cap stopped being about correctness: the gate
// went red with `Test timed out in 5000ms` on a test that passes alone, and
// the same commit was green locally. This raises the CEILING, not the bar —
// every assertion below is unchanged.
vi.setConfig({ testTimeout: 20_000, hookTimeout: 20_000 });

// `next/link` needs an app-router context that jsdom has no reason to provide,
// and this page is not testing navigation — only that the destination exists.
vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => (
    <a href={href}>{children}</a>
  ),
}));

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));



function application(overrides: Record<string, unknown> = {}) {
  return {
    id: "a1",
    job_id: "j1",
    status: "interested",
    tailored_run_id: null,
    run_status: null,
    job: {
      id: "j1",
      title: "Senior Data Analyst",
      company: "Northwind",
      location: "Toronto, ON",
      url: "https://example.com/j/1",
      semantic_match: 82,
      has_tailorable_description: true,
    },
    ...overrides,
  };
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ApplicationsPage />
    </QueryClientProvider>,
  );
}

// The page picks the board from a width query. The shared jsdom stub says every
// min-width query matches, so the register tests below would silently render the
// board; they run in the narrow layout unless a test asks for the wide one.
function viewport(wide: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: /min-width:\s*1024px/.test(query) ? wide : false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

beforeEach(() => {
  viewport(false);
  api.mockReset();
});

describe("Applications page", () => {
  it("shows a recorded date and lets the owner correct it without changing the stage", async () => {
    api.mockImplementation((_path: string, options?: { body?: Record<string, string> }) =>
      Promise.resolve({ applications: [application({
        status: "applied", submitted_at: options?.body?.submitted_on
          ? `${options.body.submitted_on}T00:00:00+00:00`
          : "2025-04-12T00:00:00+00:00",
        submission_source: "reported",
      })] }),
    );
    show();
    expect(await screen.findByText("Reported applied · 2025-04-12")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Correct date" }));
    fireEvent.change(screen.getByLabelText("Actual submission date"), { target: { value: "2025-04-11" } });
    fireEvent.click(screen.getByRole("button", { name: "Save date" }));
    await waitFor(() => expect(api).toHaveBeenCalledWith("/api/workspace/jobs/j1/select", {
      method: "POST", body: { status: "applied", submitted_on: "2025-04-11", manual_status_change: false },
    }));
    expect(await screen.findByText("Reported applied · 2025-04-11")).toBeInTheDocument();
  });

  it("leaves the date unknown for a legacy applied application", async () => {
    api.mockResolvedValue({ applications: [application({ status: "applied", submitted_at: null })] });
    show();
    expect(await screen.findByText("Submission date not recorded")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add date" })).toBeInTheDocument();
  });
  it("marks a saved job the crawl no longer finds, with the date it last saw it", async () => {
    // A saved job cannot disappear the way an unsaved one does — the Jobs page
    // filters retired postings out, the register keeps them forever — so
    // without this the row for a filled role looks exactly like a live one.
    api.mockResolvedValue({
      applications: [
        application({
          job: { ...application().job, is_active: false, last_seen_at: "2026-08-30T14:53:00Z" },
        }),
      ],
    });
    show();

    const mark = await screen.findByText("No longer listed");
    expect(mark).toBeInTheDocument();
    expect(mark.getAttribute("title")).toContain("did not find this role");
    expect(mark.getAttribute("title")).toContain("2026");
  });

  it("says nothing when the backend did not say", async () => {
    // `undefined` is a payload without the field, NOT a retired posting. The
    // register must not accuse a live role of being filled because an older
    // backend answered it.
    api.mockResolvedValue({ applications: [application()] });
    show();

    expect(await screen.findByText("Senior Data Analyst")).toBeInTheDocument();
    expect(screen.queryByText("No longer listed")).not.toBeInTheDocument();
  });

  it("reads the posting off the nested job, not off the application", async () => {
    // The whole page rendered as "Untitled role" with no company and no
    // location because it read app.title instead of app.job.title.
    api.mockResolvedValue({ applications: [application()] });
    show();

    expect(await screen.findByText("Senior Data Analyst")).toBeInTheDocument();
    expect(screen.getByText(/Northwind · Toronto, ON/)).toBeInTheDocument();
    expect(screen.queryByText("Untitled role")).not.toBeInTheDocument();
  });

  it("draws none of the reranker's reading, however fully the payload states it", async () => {
    // A DELIBERATE OMISSION, NOT AN OVERSIGHT. This register is the user's own
    // job book — what they kept, what was written for it, how far it has got.
    // A machine verdict on a posting already at "interview" argues with the
    // outcome, so the whole reading lives at /matches and on the posting page
    // instead. Asserted here because the payload never stopped carrying it and
    // a stray `job.fit` read would put it straight back.
    //
    // The payload below is deliberately COMPLETE: a page that dropped the
    // reading by failing to read it would pass a test that only sent nulls.
    api.mockResolvedValue({
      applications: [
        application({
          job: {
            ...application().job,
            semantic_match: 82,
            assayed: true,
            fit: {
              verdict: "apply",
              evidence: "Eight years of exactly the pipeline work they describe.",
              blocker: "They ask for Scala; your depth is Python.",
            },
          },
        }),
      ],
    });
    show();

    // The entry itself still renders — this is a removal, not a broken row.
    expect(await screen.findByText("Senior Data Analyst")).toBeInTheDocument();

    expect(screen.queryByText("apply")).not.toBeInTheDocument();
    expect(screen.queryByText(/Eight years/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Scala/)).not.toBeInTheDocument();
    expect(screen.queryByText("82")).not.toBeInTheDocument();
    expect(screen.queryByText(/percent/)).not.toBeInTheDocument();
  });

  it("makes the whole row open the posting, with the title as the link", async () => {
    // The row carried a separate "Open" control for the one act every entry
    // here is about, while the largest thing in it — the job title — did
    // nothing when clicked, which is what everybody tries first.
    api.mockResolvedValue({ applications: [application()] });
    show();

    const link = await screen.findByRole("link", { name: /Senior Data Analyst/ }, { timeout: 5000 });
    expect(link).toHaveAttribute("href", "https://example.com/j/1");
    expect(link).toHaveAttribute("target", "_blank");
    // The stretched-link overlay is what turns the row into the target.
    expect(link.className).toContain("after:absolute");
    expect(screen.queryByRole("link", { name: /^Open/ })).not.toBeInTheDocument();
  });

  it("opens the original posting for a job that came from the corpus", async () => {
    api.mockResolvedValue({
      applications: [
        application({
          job: { ...application().job, posting_id: "p1" },
        }),
      ],
    });
    show();

    const link = await screen.findByRole("link", { name: /Senior Data Analyst/ }, { timeout: 5000 });
    expect(link).toHaveAttribute("href", "https://example.com/j/1");
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("never substitutes an internal posting page when the original url is unsafe", async () => {
    api.mockResolvedValue({
      applications: [
        application({
          job: { ...application().job, posting_id: "p1", url: "javascript:alert(1)" },
        }),
      ],
    });
    show();

    expect(await screen.findByText("Senior Data Analyst")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Senior Data Analyst/ })).not.toBeInTheDocument();
  });

  it("still links a pasted job straight out, because there is no posting", async () => {
    api.mockResolvedValue({ applications: [application()] });
    show();

    const link = await screen.findByRole("link", { name: /Senior Data Analyst/ }, { timeout: 5000 });
    expect(link).toHaveAttribute("href", "https://example.com/j/1");
  });

  it("starts a tailoring run for the saved job", async () => {
    api.mockImplementation((path: string) =>
      path === "/api/workspace/applications"
        ? Promise.resolve({ applications: [application()] })
        : Promise.resolve({
            run_id: "r1",
            applications: [application({ tailored_run_id: "r1", run_status: "queued" })],
          }),
    );
    show();

    fireEvent.click(await screen.findByRole("button", { name: "Tailor resume" }));

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/workspace/jobs/j1/tailor", {
        method: "POST",
        // An empty body, not no body: the endpoint's payload model is required
        // and a missing one is a 422 before the route runs.
        body: {},
      }),
    );
  });

  it("hands the request to the person's agent when SwiftFit has no AI of its own", async () => {
    api.mockImplementation((path: string) =>
      path === "/api/settings/ai"
        ? Promise.resolve({ mode: "agent", ready: false, providers: [], choice: {} })
        : Promise.resolve({ applications: [application()] }),
    );
    show();

    fireEvent.click(await screen.findByRole("button", { name: "Tailor resume" }));

    expect(
      await screen.findByText("Tailor my resume in SwiftFit for Senior Data Analyst at Northwind (job_id j1)."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copy request" })).toBeInTheDocument();
    // Nothing was started on SwiftFit's side: there is no model to write it.
    expect(api).not.toHaveBeenCalledWith("/api/workspace/jobs/j1/tailor", expect.anything());
  });

  it("shows a run started before this page loaded as still in flight", async () => {
    // run_status comes from the server precisely so a reload mid-run does not
    // offer to start a second one.
    api.mockResolvedValue({
      applications: [application({ tailored_run_id: "r1", run_status: "running" })],
    });
    show();

    await waitFor(() => expect(screen.getByRole("button", { name: /Writing/ })).toBeDisabled());
    expect(screen.queryByRole("button", { name: "Tailor resume" })).not.toBeInTheDocument();
  });

  describe("cancelling a tailoring run", () => {
    function serve(cancel: (path: string) => unknown, run_status = "queued") {
      api.mockImplementation(async (path: string) =>
        path.endsWith("/cancel")
          ? cancel(path)
          : { applications: [application({ tailored_run_id: "r1", run_status })] },
      );
    }

    it("offers Cancel beside Writing and posts to the run's cancel route", async () => {
      serve(() => ({ status: "cancelled" }));
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
      await waitFor(() =>
        expect(api).toHaveBeenCalledWith("/api/agent/runs/r1/cancel", { method: "POST" }),
      );
    });

    it("says it is stopping when a running run only accepted the flag", async () => {
      serve(() => ({ status: "running" }), "running");
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
      expect(await screen.findByText(/Stopping\. This can take a few minutes/)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    });

    it("reports a cancel that failed instead of failing silently", async () => {
      serve(() => {
        throw new Error("Run not found");
      });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
      expect(await screen.findByText("Run not found")).toBeInTheDocument();
    });

    it("offers no Cancel once the run has finished", async () => {
      serve(() => ({}), "completed");
      show();

      await screen.findByRole("link", { name: "View resume" }, { timeout: 5000 });
      expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    });
  });

  it("offers the finished resume, and offers to tailor it again", async () => {
    api.mockResolvedValue({
      applications: [application({ status: "tailored", tailored_run_id: "r1", run_status: "completed" })],
    });
    show();

    // The run id, not a bare /tailor — that page opens the most recent run,
    // which after two tailored jobs is the wrong one half the time.
    expect(await screen.findByRole("link", { name: "View resume" }, { timeout: 5000 })).toHaveAttribute(
      "href",
      "/tailor?run=r1",
    );
    expect(screen.getByRole("button", { name: "Tailor again" })).toBeEnabled();
  });

  it("refuses to start a run the backend would reject for a thin JD", async () => {
    api.mockResolvedValue({
      applications: [application({ job: { ...application().job, has_tailorable_description: false } })],
    });
    show();

    expect(await screen.findByRole("button", { name: "Tailor resume" })).toBeDisabled();
    expect(screen.getByText("No job description saved yet.")).toBeInTheDocument();
  });

  it("counts each application under the stage it is actually in", async () => {
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", status: "interested" }),
        application({ id: "a2", status: "applied" }),
        application({ id: "a3", status: "rejected" }),
      ],
    });
    show();

    // Closed outcomes are not stages — they fold away rather than counting.
    expect(await screen.findByText("1 closed or skipped")).toBeInTheDocument();
  });

  it("moves an entry to another stage through the endpoint that was always there", async () => {
    // The register's whole subject is where each entry stands, and it printed
    // the stage as a stamp with no way to change it — "applied" was reachable
    // only by asking the assistant, "interview" and "offer" by no route at all.
    api.mockImplementation((path: string) => {
      if (String(path).includes("/select")) {
        return Promise.resolve({
          applications: [application({ status: "applied" })],
        });
      }
      return Promise.resolve({ applications: [application()] });
    });
    show();

    const stage = (await screen.findByLabelText(
      "Stage for Senior Data Analyst",
    )) as HTMLSelectElement;
    expect(stage.value).toBe("interested");

    fireEvent.change(stage, { target: { value: "applied" } });

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/jobs/j1/select",
        // `manual_status_change` MUST stay false: true makes the backend clear
        // `tailored_run_id` on a move back to "interested", which silently
        // discards the link to a resume the user already had written.
        { method: "POST", body: { status: "applied", manual_status_change: false } },
      ),
    );
    await waitFor(() =>
      expect(
        (screen.getByLabelText("Stage for Senior Data Analyst") as HTMLSelectElement).value,
      ).toBe("applied"),
    );
  });

  it("keeps a stage only the pipeline sets in the menu, so the field is never blank", async () => {
    // A `<select>` whose value is absent from its options renders empty, which
    // on this page would read as "no stage" for every entry the assistant had
    // parked on `skip`.
    api.mockResolvedValue({ applications: [application({ status: "skip" })] });
    show();

    const closed = await screen.findByText(/closed or skipped/);
    fireEvent.click(closed);

    const stage = (await screen.findByLabelText(
      "Stage for Senior Data Analyst",
    )) as HTMLSelectElement;
    expect(stage.value).toBe("skip");
  });

  it("gives the stages different marks, so the column can be read down", async () => {
    // Five of the seven stages came back "pen" from `statusTone`, so the one
    // column whose entire subject is where an entry stands rendered as a stack
    // of identical teal stamps. The words were right and nothing was legible
    // at a glance.
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", job_id: "j1", status: "interested" }),
        application({ id: "a2", job_id: "j2", status: "applied", job: { ...application().job, id: "j2", title: "Sent Role" } }),
        application({ id: "a3", job_id: "j3", status: "interview", job: { ...application().job, id: "j3", title: "Live Role" } }),
        application({ id: "a4", job_id: "j4", status: "offer", job: { ...application().job, id: "j4", title: "Won Role" } }),
      ],
    });
    show();

    const classOf = async (title: string) =>
      (await screen.findByLabelText(`Stage for ${title}`)).className;

    const saved = await classOf("Senior Data Analyst");
    const sent = await classOf("Sent Role");
    const live = await classOf("Live Role");
    const won = await classOf("Won Role");

    // Nothing has happened to a saved entry, work has been done on a sent one,
    // somebody replied to a live one, and an offer is the outcome.
    expect(saved).toContain("text-ink-3");
    expect(sent).toContain("text-pen");
    expect(live).toContain("text-flag");
    expect(won).toContain("text-pass");
    expect(new Set([saved, sent, live, won]).size).toBe(4);
  });

  it("does not offer to tailor a resume for a job that is over", async () => {
    // The archive rendered the full-width register row inside a 272px panel,
    // so a rejection's loudest control was a filled button offering to spend a
    // paid tailoring run on a job that had already ended.
    api.mockResolvedValue({ applications: [application({ status: "rejected" })] });
    show();

    fireEvent.click(await screen.findByText(/closed or skipped/));

    expect(await screen.findByLabelText("Stage for Senior Data Analyst")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Tailor\b/ })).not.toBeInTheDocument();
  });

  it("keeps the filled button for the entries where tailoring is the next thing", async () => {
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", job_id: "j1", status: "interested" }),
        application({ id: "a2", job_id: "j2", status: "interview", job: { ...application().job, id: "j2", title: "Live Role" } }),
      ],
    });
    show();

    const buttons = await screen.findAllByRole("button", { name: "Tailor resume" });
    // `bg-pen` is the filled variant. An entry already out with an employer
    // keeps the action in outline rather than leading the row with it.
    expect(buttons[0]!.className).toContain("bg-pen");
    expect(buttons[1]!.className).not.toContain("bg-pen");
  });

  it("lets a user drop a job without claiming they were rejected", async () => {
    // The only exit this menu offered was "Rejected", and the summary counts a
    // rejection as an application AND as a reply. Somebody clearing three jobs
    // they had gone off was therefore telling their own funnel they had applied
    // to three and heard back from three.
    api.mockImplementation((path: string) => {
      if (String(path).includes("/select")) {
        return Promise.resolve({ applications: [application({ status: "discarded" })] });
      }
      return Promise.resolve({ applications: [application()] });
    });
    show();

    const stage = (await screen.findByLabelText(
      "Stage for Senior Data Analyst",
    )) as HTMLSelectElement;
    expect(
      Array.from(stage.options).map((option) => option.textContent),
    ).toContain("Not right now");

    fireEvent.change(stage, { target: { value: "discarded" } });

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith("/api/workspace/jobs/j1/select", {
        method: "POST",
        body: { status: "discarded", manual_status_change: false },
      }),
    );
    // Out of the open register and into the archive, which is shut — so the
    // entry is gone from the page rather than merely restamped.
    await waitFor(() => expect(screen.getByText("1 closed or skipped")).toBeInTheDocument());
  });

  it("lets the person mark a job Not right now themselves", async () => {
    // THE SAME ACTION THE AGENT HAS. The agent discards when the user says so or
    // the posting is gone; the person has to be able to say it too, or the two
    // drift — a row the agent could close and they could not.
    api.mockResolvedValue({
      applications: [application({ status: "tailored", tailored_run_id: "r1" })],
      runs: [],
    });
    show();

    const stage = (await screen.findByLabelText(
      "Stage for Senior Data Analyst",
    )) as HTMLSelectElement;
    api.mockClear();
    api.mockResolvedValue({ applications: [], application_stats: {} });

    fireEvent.change(stage, { target: { value: "discarded" } });

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/jobs/j1/select",
        expect.objectContaining({
          method: "POST",
          body: { status: "discarded", manual_status_change: false },
        }),
      );
    });
  });

  it("lets the person mark a job Could not submit themselves", async () => {
    api.mockResolvedValue({
      applications: [application({ status: "tailored", tailored_run_id: "r1" })],
      runs: [],
    });
    show();

    const stage = (await screen.findByLabelText(
      "Stage for Senior Data Analyst",
    )) as HTMLSelectElement;
    api.mockClear();
    api.mockResolvedValue({ applications: [], application_stats: {} });

    fireEvent.change(stage, { target: { value: "submission_failed" } });

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/jobs/j1/select",
        expect.objectContaining({
          method: "POST",
          body: { status: "submission_failed", manual_status_change: false },
        }),
      );
    });
  });

  it("separates the decisions from the stages, and the closed records from both", async () => {
    // THREE GROUPS, AND EACH ONE IS A DIFFERENT KIND OF THING. The progression
    // is the stages a person tracks; "You can say" holds the two judgements an
    // AGENT also records — a block it could not get past, and that there will be
    // no attempt; "Closed" is the employer's answer, a fact rather than a call.
    //
    // Grouping them matters because the middle one is new: leaving "Not right
    // now" among the closed records read as the same kind of terminal state as a
    // rejection, when it is a reversible decision.
    api.mockResolvedValue({ applications: [application()] });
    show();

    const stage = (await screen.findByLabelText(
      "Stage for Senior Data Analyst",
    )) as HTMLSelectElement;
    const groups = Array.from(stage.querySelectorAll("optgroup")).map((g) => g.label);
    expect(groups).toEqual(["Stage", "You can say", "Closed"]);

    const valuesIn = (label: string) =>
      Array.from(stage.querySelectorAll(`optgroup[label="${label}"] option`)).map(
        (o) => (o as HTMLOptionElement).value,
      );
    expect(valuesIn("You can say")).toEqual(["submission_failed", "discarded"]);
    expect(valuesIn("Closed")).toEqual(["rejected"]);
    // Walking away is still not a step after an offer: it is not in "Stage".
    expect(valuesIn("Stage")).not.toContain("discarded");
  });

  it("offers a way in for a job the user found themselves", async () => {
    api.mockResolvedValue({ applications: [] });
    show();

    // SHUT ON ARRIVAL. The register is what a person opens this page to read;
    // an open form above it would push the first entry off a phone screen for
    // an action most visits do not take. The behaviour inside the fold is
    // covered by `components/applications/__tests__/add-by-link.test.tsx`.
    const fold = await screen.findByText("Add a job by link");
    expect(fold.closest("details")?.open).toBe(false);
  });

  it("points an empty register at both ways to fill it", async () => {
    api.mockResolvedValue({ applications: [] });
    show();

    // "Browse jobs" is the corpus; the fold above is the link. A first-run
    // empty state that named only the first left the second undiscoverable on
    // the one screen where a person has nothing else to look at.
    expect(await screen.findByText("Nothing here yet")).toBeInTheDocument();
    expect(screen.getByText(/paste the link to/i)).toBeInTheDocument();
  });
});

describe("Batch tailoring selection", () => {
  it("selects several interested jobs and tailors them in one batch call", async () => {
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", job_id: "j1" }),
        application({
          id: "a2",
          job_id: "j2",
          job: { ...application().job, id: "j2", title: "Data Engineer", url: "https://example.com/j/2" },
        }),
        // Already applied: NOT selectable — the batch targets the Interested stage.
        application({
          id: "a3",
          job_id: "j3",
          status: "applied",
          job: { ...application().job, id: "j3", title: "BI Developer" },
        }),
      ],
    });
    show();
    await screen.findByText("Senior Data Analyst");

    // Two selectable rows plus the "Select all" control.
    expect(screen.getAllByRole("checkbox").length).toBe(3);

    // Select all → the batch button names the count.
    fireEvent.click(screen.getByLabelText("Select all 2 ready to tailor"));
    expect(screen.getByRole("button", { name: "Tailor 2 selected" })).toBeInTheDocument();

    // Tailor → exactly one batch call with both job ids, in register order.
    api.mockResolvedValue({ applications: [], failed: [] });
    fireEvent.click(screen.getByRole("button", { name: "Tailor 2 selected" }));

    await waitFor(() => {
      expect(api).toHaveBeenCalledWith(
        "/api/workspace/jobs/tailor-batch",
        expect.objectContaining({ method: "POST", body: { job_ids: ["j1", "j2"] } }),
      );
    });
  });

  it("does not offer selection when nothing is sitting at Interested", async () => {
    api.mockResolvedValue({
      applications: [
        application({
          id: "a1",
          status: "applied",
          job: { ...application().job, title: "Data Engineer" },
        }),
        application({
          id: "a2",
          status: "tailored",
          tailored_run_id: "r2",
          run_status: "completed",
          job: { ...application().job, id: "j2", title: "BI Developer" },
        }),
      ],
    });
    show();
    await screen.findByText("Data Engineer");

    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /Tailor \d+ selected/ })).toBeNull();
  });
});

describe("Applications search", () => {
  function three() {
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", job: { ...application().job, title: "Senior Data Analyst", company: "Northwind" } }),
        application({ id: "a2", status: "applied", job: { ...application().job, id: "j2", title: "BI Developer", company: "Contoso" } }),
        application({ id: "a3", status: "rejected", job: { ...application().job, id: "j3", title: "Data Engineer", company: "Fabrikam" } }),
      ],
    });
  }

  it("narrows the register as the user types, across title and company", async () => {
    three();
    show();
    await screen.findByText("Senior Data Analyst");
    const box = screen.getByRole("searchbox", { name: "Search applications" });
    fireEvent.change(box, { target: { value: "conto" } });
    expect(screen.queryByText("Senior Data Analyst")).toBeNull();
    expect(screen.getByText("BI Developer")).toBeTruthy();
    expect(screen.getByText(/Showing/).textContent).toMatch(/1.*of.*2 open/);
    fireEvent.change(box, { target: { value: "data" } });
    expect(screen.getByText("Senior Data Analyst")).toBeTruthy();
    expect(screen.queryByText("BI Developer")).toBeNull();
  });

  it("finds closed entries too, opens the archive on a match, and says so when nothing open matches", async () => {
    three();
    show();
    await screen.findByText("Senior Data Analyst");
    fireEvent.change(screen.getByRole("searchbox", { name: "Search applications" }), {
      target: { value: "fabrikam" },
    });
    expect(screen.getByText(/Nothing open matches/)).toBeTruthy();
    expect(screen.getByText(/1 closed entry matches/)).toBeTruthy();
    const fold = screen.getByText("1 of 1 closed or skipped match").closest("details");
    expect(fold?.open).toBe(true);
    expect(screen.getByText("Data Engineer")).toBeTruthy();
  });

  it("clears with the button and with Escape, restoring the whole register", async () => {
    three();
    show();
    await screen.findByText("Senior Data Analyst");
    const box = screen.getByRole("searchbox", { name: "Search applications" });
    fireEvent.change(box, { target: { value: "zzz" } });
    expect(screen.getByText(/Nothing open matches/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByText("Senior Data Analyst")).toBeTruthy();
    expect(screen.getByText("BI Developer")).toBeTruthy();
    fireEvent.change(box, { target: { value: "zzz" } });
    fireEvent.keyDown(box, { key: "Escape" });
    expect((box as HTMLInputElement).value).toBe("");
    expect(screen.getByText("BI Developer")).toBeTruthy();
  });

  it("shows no search box on an empty register", async () => {
    api.mockResolvedValue({ applications: [] });
    show();
    await screen.findByText("Nothing here yet");
    expect(screen.queryByRole("searchbox")).toBeNull();
  });
});

describe("an application an agent could not submit", () => {
  it("is visible, under its own heading", async () => {
    // THE FAILURE THIS GUARDS IS SILENCE. The list is built by iterating
    // OPEN_STAGES, so a stage with no entry there renders the row NOWHERE —
    // not filtered out, absent. For "we tried and could not submit" that leaves
    // the person unable to see it, retry it, or do the one thing the block
    // needs, which is the whole reason the stage exists.
    api.mockResolvedValue({
      applications: [application({ status: "submission_failed" })],
      runs: [],
    });

    show();

    // The heading AND the stage control both name it — the control shows the
    // current value — so this asserts the group rather than a string count.
    const heading = await screen.findByRole("heading", { name: "Could not submit" });
    expect(heading).toBeTruthy();
    expect(screen.getByText("Senior Data Analyst")).toBeTruthy();
  });

  it("offers the stage as a choice, so the person can mark it themselves", async () => {
    // The person is the one who does whatever the block needs, so recording "I
    // did that, and it is still not sent" has to be theirs — like every other
    // stage. Offered only as the current value, a row marked by mistake could
    // not be moved by hand.
    api.mockResolvedValue({
      applications: [application({ status: "submission_failed" })],
      runs: [],
    });

    show();

    const stage = await screen.findByRole("combobox", { name: /Stage for/ });
    expect(stage).toBeTruthy();
    const labels = Array.from(stage.querySelectorAll("option")).map((o) => o.textContent);
    expect(labels).toContain("Could not submit");
    // And it is offered among the open stages, not as a closed exit.
    expect(labels).toContain("Tailored");
    expect(labels).toContain("Applied");
  });

  it("is not treated as finished", async () => {
    // `CLOSED` drives the collapsed section. A blocked application is open work,
    // so it must be on the open side of that split.
    api.mockResolvedValue({
      applications: [application({ status: "submission_failed" })],
      runs: [],
    });

    show();

    await screen.findByText("Senior Data Analyst");
    expect(screen.queryByText("Nothing here yet")).toBeNull();
  });
});

  it("says WHY it could not be submitted", async () => {
    // The reason is recorded because the responses differ: a captcha needs the
    // person in the tab, an email confirmation needs them in their inbox. A row
    // that only says "could not submit" leaves them to guess which.
    api.mockResolvedValue({
      applications: [
        application({
          status: "submission_failed",
          data: { reason: "Needs a captcha solved in the tab." },
        }),
      ],
      runs: [],
    });

    show();

    expect(await screen.findByText("Needs a captcha solved in the tab.")).toBeTruthy();
  });

  it("puts the reason on its own line, outside the row's control cluster", async () => {
    // THE LAYOUT REASON. The stage control's cluster is `shrink-0` on a shared
    // flex line, so a reason rendered inside it widened the cluster by its
    // longest unbroken word and pushed the stage select off the right edge,
    // breaking the alignment the three clusters exist to provide. As a sibling
    // with `w-full` it starts a new flex line instead.
    api.mockResolvedValue({
      applications: [
        application({
          status: "submission_failed",
          data: { reason: "Supercalifragilisticexpialidocious_CAPTCHA_CHALLENGE_ID" },
        }),
      ],
      runs: [],
    });

    show();

    const reason = await screen.findByText(/Supercalifragilistic/);
    expect(reason.tagName).toBe("P");
    expect(reason.className).toContain("w-full");
    expect(reason.className).toContain("break-words");
    // Above the title's row-wide link overlay, like every other control here.
    expect(reason.className).toContain("relative");

    // The control itself is NOT the reason's parent any more.
    const stage = screen.getByRole("combobox", { name: /Stage for/ });
    expect(stage.closest("span")?.textContent).not.toContain("Supercalifragilistic");
  });

  it("sits between the job details and the buttons", async () => {
    // THE PLACEMENT IS THE POINT: this is why the thing the buttons do has not
    // happened yet, so it reads after the job and before the controls.
    //
    // Below `lg:` the `order` classes do nothing and the note's `w-full` starts
    // a new flex line after the identity cluster, which is the same reading.
    // From `lg:` the row is one line and the slots express it: identity is left
    // at 0, the note takes 2, the actions 3 and the stage 4.
    api.mockResolvedValue({
      applications: [
        application({
          status: "submission_failed",
          tailored_run_id: "r1",
          // "View resume" is rendered only for a COMPLETED run, so the fixture
          // has to carry it for the placement below to mean anything.
          run_status: "completed",
          data: { reason: "Needs a captcha solved in the tab." },
        }),
      ],
      runs: [],
    });

    show();

    const reason = await screen.findByText("Needs a captcha solved in the tab.");
    expect(reason.className).toContain("lg:order-2");

    // A DIRECT CHILD OF THE ROW. This is the assertion that was missing: the
    // note was first written inside `StatusControl`, so it was a grandchild of
    // the row and `lg:order-2` on it did nothing at all. Checking the class
    // alone passed while the note sat inside the stage cluster.
    const row = reason.closest("li");
    expect(row).toBeTruthy();
    expect(reason.parentElement).toBe(row);

    // AND THE WHOLE SOURCE ORDER IS THE READING BELOW `lg:`, where the order
    // classes do nothing. Asserting only "note before controls" passed while the
    // STAGE still preceded the buttons in the source, which put the stage above
    // View resume in the mobile stack — the note was in the middle of the wrong
    // pair. So all three are ordered here.
    const controls = row!.querySelector("[class*='lg:order-3']");
    const stage = row!.querySelector("[class*='lg:order-4']");
    expect(controls).toBeTruthy();
    expect(stage).toBeTruthy();

    const precedes = (a: Element, b: Element) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(precedes(reason, controls!)).toBe(true);
    expect(precedes(controls!, stage!)).toBe(true);

    // The clusters the note sits between are the ones carrying those slots.
    expect(controls!.contains(await screen.findByRole("link", { name: "View resume" }))).toBe(true);
    expect(stage!.contains(screen.getByRole("combobox", { name: /Stage for/ }))).toBe(true);
  });

  it("shows no reason line for any other stage", async () => {
    api.mockResolvedValue({
      applications: [
        application({ status: "tailored", data: { reason: "left over from an earlier attempt" } }),
      ],
      runs: [],
    });

    show();

    await screen.findByText("Senior Data Analyst");
    expect(screen.queryByText(/left over from an earlier attempt/)).toBeNull();
  });


describe("the board, on a wide screen", () => {
  it("lays the stages out as columns, with the pipeline's own stages always present", async () => {
    viewport(true);
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", status: "interested" }),
        application({
          id: "a2",
          job_id: "j2",
          status: "applied",
          job: { id: "j2", title: "Data Engineer", company: "Acme", location: "Remote", url: "https://example.com/j/2" },
        }),
      ],
    });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ApplicationsPage />
      </QueryClientProvider>,
    );

    await screen.findByText("Senior Data Analyst");
    for (const stage of ["Interested", "Tailored", "Applied", "Interview", "Offer"]) {
      expect(screen.getByRole("heading", { name: stage, level: 2 })).toBeInTheDocument();
    }
    // Every card carries its own stage control: that is how a card moves.
    expect(screen.getAllByRole("combobox").length).toBeGreaterThanOrEqual(2);
    // Nothing is drawn twice.
    expect(screen.getAllByText("Senior Data Analyst")).toHaveLength(1);
  });
});


describe("choosing which stages to see", () => {
  function stages() {
    api.mockResolvedValue({
      applications: [
        application({ id: "a1", job_id: "j1", status: "interested", job: { id: "j1", title: "Interested role", company: "A", location: "X", url: "https://e.com/1" } }),
        application({ id: "a2", job_id: "j2", status: "tailored", tailored_run_id: "r2", job: { id: "j2", title: "Tailored role", company: "B", location: "X", url: "https://e.com/2" } }),
        application({ id: "a3", job_id: "j3", status: "applied", job: { id: "j3", title: "Applied role", company: "C", location: "X", url: "https://e.com/3" } }),
      ],
    });
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ApplicationsPage />
      </QueryClientProvider>,
    );
  }
  const chip = (name: string) =>
    fireEvent.click(
      screen.getByRole("button", { name, pressed: false }),
    );

  it("shows every stage by default", async () => {
    stages();
    expect(await screen.findByText("Interested role")).toBeInTheDocument();
    expect(screen.getByText("Tailored role")).toBeInTheDocument();
    expect(screen.getByText("Applied role")).toBeInTheDocument();
  });

  it("keeps only what has not been sent when asked", async () => {
    stages();
    await screen.findByText("Interested role");
    chip("Not sent yet");
    expect(screen.getByText("Interested role")).toBeInTheDocument();
    expect(screen.getByText("Tailored role")).toBeInTheDocument();
    expect(screen.queryByText("Applied role")).not.toBeInTheDocument();
  });

  it("narrows to a single stage", async () => {
    stages();
    await screen.findByText("Interested role");
    chip("Tailored");
    expect(screen.getByText("Tailored role")).toBeInTheDocument();
    expect(screen.queryByText("Interested role")).not.toBeInTheDocument();
  });
});
