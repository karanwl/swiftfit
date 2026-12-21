import { describe, expect, it } from "vitest";
import {
  matchesFilter,
  searchStats,
  type SummaryApplication,
} from "@/components/applications/search-summary";














const day = 86_400_000;
const ago = (n: number) => new Date(Date.now() - n * day).toISOString();

const app = (over: Partial<SummaryApplication> = {}): SummaryApplication => ({
  status: "interested",
  created_at: ago(30),
  updated_at: ago(30),
  ...over,
});

describe("the ladder the next actions are read off", () => {
  it("reads tailoring from the run id, which outlives the stage", () => {
    // `status` is one value, so moving to "applied" erases the fact that a
    // resume was written. The run id is evidence rather than inference — and
    // without it this entry would be offered as work still to do.
    expect(searchStats([app({ status: "interested", tailored_run_id: "r1" })]).untailored).toBe(0);
    expect(searchStats([app({ status: "interested", tailored_run_id: "r1" })]).unsent).toBe(1);
  });

  it("never infers tailoring from a later stage", () => {
    // Tailoring is the one OPTIONAL step: a person can apply with their base
    // resume and never write a tailored one. Inferring it from status would
    // report all three of these as having a resume written.
    const apps = [
      app({ status: "rejected" }),
      app({ status: "offer" }),
      app({ status: "applied" }),
    ];

    // None has a run id, so none has been tailored — and none is offered as
    // "ready to send", which is tailored-but-not-applied.
    expect(searchStats(apps).unsent).toBe(0);
  });

  it("counts a rejection as applied and as a reply", () => {
    // The one status whose history cannot be recovered. Treating it as never
    // sent would make the funnel improve every time something failed; treating
    // it as still waiting would offer a dead application as worth chasing.
    const apps = [app({ status: "rejected", updated_at: ago(60) })];

    expect(searchStats(apps).awaitingReply).toBe(0);
    expect(searchStats(apps).waiting).toBe(0);
    expect(searchStats(apps).untailored).toBe(1);
  });

  it("does not count an entry the USER walked away from as an application", () => {
    // `discarded`/`skip` are the assistant's "not interested" states. Treating
    // them as applications would inflate every number the prompt is built on.
    const apps = [app({ status: "discarded" }), app({ status: "skip" })];
    const stats = searchStats(apps);

    expect(stats.total).toBe(2);
    expect([stats.untailored, stats.unsent, stats.waiting, stats.awaitingReply]).toEqual([
      0, 0, 0, 0,
    ]);
  });
});

describe("the next actions", () => {
  it("finds resumes that were written and never sent", () => {
    // The most actionable number in a job search: the work is done and the
    // application is one click from counting.
    const apps = [
      app({ status: "interested", tailored_run_id: "r1" }),
      app({ status: "applied", tailored_run_id: "r2" }),
      app({ status: "interested" }),
    ];

    expect(searchStats(apps).unsent).toBe(1);
    expect(apps.filter((a) => matchesFilter(a, "unsent"))).toHaveLength(1);
  });

  it("finds saved jobs with no resume yet", () => {
    const apps = [app(), app({ tailored_run_id: "r1" })];

    expect(searchStats(apps).untailored).toBe(1);
  });

  it("counts an applied-without-tailoring entry as still having no resume", () => {
    // It is a true statement about that entry, and the honest consequence of
    // reading tailoring from evidence rather than from stage order.
    expect(searchStats([app({ status: "applied" })]).untailored).toBe(1);
  });

  it("finds applications old enough to chase, and leaves fresh ones alone", () => {
    const apps = [
      app({ status: "applied", submitted_at: ago(20), updated_at: ago(1) }),
      app({ status: "applied", submitted_at: ago(3), updated_at: ago(20) }),
      // Already replied to — nothing to chase.
      app({ status: "interview", updated_at: ago(40) }),
    ];

    expect(searchStats(apps).waiting).toBe(1);
    expect(apps.filter((a) => matchesFilter(a, "waiting"))).toHaveLength(1);
  });

  it("does not guess a follow-up date from a legacy application's update", () => {
    expect(searchStats([app({ status: "applied", updated_at: ago(80) })]).waiting).toBe(0);
  });

  it("never offers an abandoned entry as work to do", () => {
    const apps = [app({ status: "discarded" }), app({ status: "skip" })];
    const stats = searchStats(apps);

    expect([stats.unsent, stats.untailored, stats.waiting]).toEqual([0, 0, 0]);
    for (const filter of ["unsent", "untailored", "waiting"] as const) {
      expect(apps.some((a) => matchesFilter(a, filter))).toBe(false);
    }
  });

  it("counts the same rows the filter shows", () => {
    // The panel's number and the register's list come from one predicate, so
    // "3 resumes written, not sent" cannot open a list of four.
    const apps = [
      app({ status: "interested", tailored_run_id: "r1" }),
      app({ status: "tailored" }),
      app({ status: "applied" }),
      app({ status: "discarded", tailored_run_id: "r3" }),
    ];
    const stats = searchStats(apps);

    expect(apps.filter((a) => matchesFilter(a, "unsent"))).toHaveLength(stats.unsent);
    expect(apps.filter((a) => matchesFilter(a, "untailored"))).toHaveLength(stats.untailored);
  });

  it("an empty filter selects everything", () => {
    expect(matchesFilter(app({ status: "discarded" }), "")).toBe(true);
  });
});

describe("when the reassurance about silence appears", () => {
  it("knows when silence is the state, so the reassurance is never misplaced", () => {
    // It appears only for somebody with applications out and nothing back —
    // the lowest point of the process — and never as consolation for a failure.
    const waiting = [
      app({ status: "applied" }),
      app({ status: "applied" }),
      app({ status: "applied" }),
    ];
    expect(searchStats(waiting).awaitingReply).toBe(3);

    const answered = [app({ status: "interview" }), app({ status: "responded" })];
    expect(searchStats(answered).awaitingReply).toBe(0);
  });

  it("does not count an abandoned entry as an application awaiting a reply", () => {
    expect(searchStats([app({ status: "discarded" })]).awaitingReply).toBe(0);
  });
});

  it("counts an application an agent could not submit as still to send", () => {
    // THE COUNT THAT WOULD HAVE GONE MISSING. `unsent` is
    // `reached("tailored") && !reached("applied")`, so a stage ranked between
    // those two is in neither half: not "reached tailored" if ranked below, and
    // "reached applied" if ranked above. Ranked WITH tailored, a blocked
    // application is what it is — written and not yet sent — and the person's
    // "resumes ready to send" number keeps pointing at it.
    // `tailored_run_id` is required, not decoration: tailoring is read from the
    // run id rather than inferred from the stage, so a blocked application
    // without one is not "reached tailored" and correctly counts as nothing.
    // The server sets it — an application only reaches this stage through a
    // tailored run — so the fixture carries it too.
    const blocked = app({ status: "submission_failed", tailored_run_id: "r1" });
    const stats = searchStats([blocked]);
    expect(stats.unsent).toBe(1);

    // And it is offered by that filter, not merely counted.
    expect(matchesFilter(blocked, "unsent")).toBe(true);

    // Once it lands it stops being unsent, like any other.
    expect(searchStats([app({ status: "applied" })]).unsent).toBe(0);
  });
