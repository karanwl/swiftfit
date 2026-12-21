"use client";

import { ChevronRightIcon } from "@/components/ui/icons";


































const RANK = {
  interested: 0,
  tailored: 1,
  // RANKED WITH `tailored`, NOT AFTER IT. `unsent` is
  // `reached("tailored") && !reached("applied")`, so a stage between the two
  // would be counted in NEITHER: ranked below `tailored` it is not "reached
  // tailored" and drops out of the count, and the person's own "resumes ready
  // to send" number silently excludes the applications an agent already tried
  // and could not send. Those are the ones that most need chasing.
  submission_failed: 1,
  applied: 2,
  responded: 3,
  interview: 4,
  offer: 5,
} as const satisfies Record<string, number>;




const ABANDONED = new Set(["discarded", "skip"]);




const STALE_DAYS = 14;

export interface SummaryApplication {
  status?: string;
  tailored_run_id?: string | null;
  created_at?: string;
  updated_at?: string;
  submitted_at?: string | null;


  job?: { title?: string; company?: string } | null;
}

export type SearchFilter = "" | "untailored" | "unsent" | "waiting";

function statusOf(app: SummaryApplication): string {
  return String(app.status ?? "interested");
}


function reached(app: SummaryApplication, stage: keyof typeof RANK | string): boolean {
  const status = statusOf(app);
  const want = (RANK as Record<string, number>)[stage] ?? 0;

  // TAILORING IS EVIDENCE, NEVER INFERENCE, and it is the one stage that works
  // this way. Everything else is a gate — you cannot be interviewed without
  // having applied — but tailoring is OPTIONAL: a person can apply to a job
  // with their base resume and never write a tailored one. Deriving it from a
  // later status counted every rejected application as tailored, including the
  // ones no resume was ever written for, and quietly turned the single number
  // this product exists to produce into a guess.
  if (stage === "tailored") return Boolean(app.tailored_run_id) || status === "tailored";

  if (ABANDONED.has(status)) return want === 0;
  // See the class note: a rejection is a reply to an application.
  if (status === "rejected") return want <= RANK.responded;
  return ((RANK as Record<string, number>)[status] ?? 0) >= want;
}

const days = (iso?: string): number => {
  // An unknown submission date cannot establish that a follow-up is overdue.
  if (!iso) return 0;
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return 0;
  return (Date.now() - then) / 86_400_000;
};

export interface SearchStats {



  total: number;
  untailored: number;
  unsent: number;
  waiting: number;


  awaitingReply: number;





  heardBack: number;
}



export function searchStats(applications: SummaryApplication[]): SearchStats {
  const live = applications.filter((app) => !ABANDONED.has(statusOf(app)));

  return {
    total: applications.length,
    awaitingReply: live.filter(
      (app) => reached(app, "applied") && !reached(app, "responded"),
    ).length,
    heardBack: applications.filter((app) => reached(app, "responded")).length,
    untailored: live.filter((app) => !reached(app, "tailored")).length,
    unsent: live.filter((app) => reached(app, "tailored") && !reached(app, "applied")).length,
    waiting: live.filter(
      (app) =>
        reached(app, "applied") &&
        !reached(app, "responded") &&
        days(app.submitted_at ?? undefined) >= STALE_DAYS,
    ).length,
  };
}



export function matchesFilter(app: SummaryApplication, filter: SearchFilter): boolean {
  if (!filter) return true;
  if (ABANDONED.has(statusOf(app))) return false;
  if (filter === "untailored") return !reached(app, "tailored");
  if (filter === "unsent") return reached(app, "tailored") && !reached(app, "applied");
  return (
    reached(app, "applied") &&
    !reached(app, "responded") &&
    days(app.submitted_at ?? undefined) >= STALE_DAYS
  );
}

export function SearchSummary({
  applications,
  filter,
  onFilter,
}: {
  applications: SummaryApplication[];
  filter: SearchFilter;
  onFilter: (filter: SearchFilter) => void;
}) {
  const stats = searchStats(applications);
  if (stats.total === 0) return null;

  // ONE SUGGESTION, ORDERED BY HOW MUCH OF THE WORK IS ALREADY DONE. Three
  // simultaneous prompts is a chore list, and a chore list is the thing this
  // panel is trying not to be. The rest stay reachable as quiet filters.
  const opportunities: { key: SearchFilter; count: number; lead: string; hint: string }[] = (
    [
      {
        key: "unsent" as const,
        count: stats.unsent,
        lead: stats.unsent === 1 ? "resume ready to send" : "resumes ready to send",
        hint: "Written and waiting. The hard part is already behind you.",
      },
      {
        key: "waiting" as const,
        count: stats.waiting,
        lead: "worth a follow-up",
        hint: `Sent over ${STALE_DAYS} days ago. A short nudge is normal, and often works.`,
      },
      {
        key: "untailored" as const,
        count: stats.untailored,
        lead: stats.untailored === 1 ? "job ready to tailor" : "jobs ready to tailor",
        hint: "Saved and waiting for a resume whenever you have the energy.",
      },
    ] as const
  )
    .filter((o) => o.count > 0)
    .map((o) => ({ ...o }));

  const [next, ...rest] = opportunities;

  return (
    // A BAND OF THE APPLICATIONS HEAD, and by now only one thing wide.
    <section className="space-y-snug" aria-label="What to do next">
      {/* Said once, only when silence is actually the state, and never as
          consolation for something that failed. Somebody with applications out
          and nothing back is at the lowest point of this process and is usually
          reading it as a verdict on themselves. It is not one, and that is a
          fact rather than a kindness. */}
      {stats.awaitingReply >= 3 && stats.heardBack === 0 && (
        <p className="text-micro text-ink-3">
          {stats.awaitingReply} applications are still out. Most never get a reply, and that is how
          hiring works, not a reading on you.
        </p>
      )}

      {/* ONE ROW WHERE THERE IS ROOM FOR ONE. The prompt and the "also
          waiting" chips were stacked unconditionally, which is two lines of
          head above a list on a page whose whole complaint was how far down
          the list starts. They share a line from `sm:` up and stack below it,
          which is the width at which they genuinely do not fit. */}
      {next && (
        <div className="flex flex-col gap-1 sm:flex-row sm:items-baseline sm:gap-3">
          <button
            type="button"
            onClick={() => onFilter(filter === next.key ? "" : next.key)}
            aria-pressed={filter === next.key}
            className={`hit-target hit-auto flex w-full min-w-0 flex-1 flex-wrap items-baseline gap-x-2 gap-y-0.5 border px-2 py-1.5 text-left transition-colors duration-(--duration-fast) ${
              filter === next.key
                ? "border-pen-border bg-pen-soft"
                : "border-rule hover:bg-field-2"
            }`}
          >
            <span className="text-meta text-ink-2">Next:</span>
            <span className="measured text-meta tabular-nums text-ink">{next.count}</span>
            <span className="text-meta text-ink">{next.lead}</span>
            <span className="w-full text-micro text-ink-3 sm:w-auto sm:flex-1">{next.hint}</span>
            <span className="text-micro text-pen">
              {filter === next.key ? "Showing" : "Show"}
            </span>
          </button>

          {rest.length > 0 && (
            <p className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 px-2 text-micro text-ink-3">
              <span>Also waiting:</span>
              {rest.map((other) => (
                <button
                  key={other.key}
                  type="button"
                  onClick={() => onFilter(filter === other.key ? "" : other.key)}
                  aria-pressed={filter === other.key}
                  // REAL HEIGHT, NOT THE `hit-target` OVERLAY. These wrap on a
                  // narrow screen, and a 44px pseudo-element on a chip sitting
                  // 22px below another one overlaps it — the taps land on the
                  // wrong control. `min-h-6` clears the floor with geometry
                  // that cannot collide with its neighbour.
                  // `gap-1` RATHER THAN A SPACE CHARACTER. This is a flex
                  // container, and flex layout drops the whitespace text node
                  // between two children — so the markup's `{count} {lead}`
                  // rendered as "5jobs ready to tailor" on every viewport the
                  // page has ever been captured at.
                  className={`inline-flex min-h-6 items-center gap-1 underline decoration-rule-strong underline-offset-2 hover:text-ink-2 ${
                    filter === other.key ? "text-pen" : ""
                  }`}
                >
                  <span className="measured tabular-nums">{other.count}</span>
                  <span>{other.lead}</span>
                </button>
              ))}
            </p>
          )}
        </div>
      )}

    </section>
  );
}
