"use client";

import { useRef, useState } from "react";
import { useMinWidth } from "@/lib/use-min-width";
import Link from "next/link";
import type { Route } from "next";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { pollInterval } from "@/lib/poll-interval";
import { api } from "@/lib/api";
import { httpUrl } from "@/lib/urls";
import { Button, Slip, Mark, buttonClass } from "@/components/ui/primitives";
import {
  Page,
  PageHeader,
  EmptyState,
  SkeletonList,
  errorText,
} from "@/components/ui/layout";
import { ChevronDownIcon, CloseIcon, ExternalIcon, RepeatIcon } from "@/components/ui/icons";
import {
  SearchSummary,
  matchesFilter,
  type SearchFilter,
} from "@/components/applications/search-summary";
import { RegisterFold } from "@/components/applications/register-controls";
import { matchesQuery } from "@/components/applications/search-query";
import { AddByLink } from "@/components/applications/add-by-link";
import { AskYourAgent, tailorRequest } from "@/components/applications/ask-your-agent";
import { agentDoesTheWork, useAiSettings } from "@/lib/ai-settings";





const CLOSED = new Set(["rejected", "discarded", "skip"]);




























const SETTABLE = [
  ["interested", "Interested"],
  ["tailored", "Tailored"],
  ["applied", "Applied"],
  ["responded", "Responded"],
  ["interview", "Interview"],
  ["offer", "Offer"],
] as const;

//: THE STAGE AN ATTEMPT COULD NOT GET PAST, AND THE ONE THAT SAYS THERE WILL BE
//: NO ATTEMPT. They are one group because they are one kind of thing: a
//: judgement the agent API also records, and the only two stages a row is moved
//: to WITHOUT the application progressing. The person sets them by hand for the
//: same reasons the agent does — "the captcha beat me", "I am not applying".
//:
//: NOT IN `EXITS`, because neither is the same as closing a record: a block is
//: work that is still owed, and discarding is reversible by moving the row back.
const DECISIONS = [
  ["submission_failed", "Could not submit"],
  ["discarded", "Not right now"],
] as const;

const EXITS = [
  // Deliberately NOT "Discarded" or "Skipped". This one describes the record
  // being closed — the employer said no — which is a fact rather than a choice.
  ["rejected", "Rejected"],
] as const;

type Option = readonly [string, string];
interface OptionGroup {
  label: string;
  options: ReadonlyArray<Option>;
}













//: A label for a stage this control does not offer, so the current value never
//: renders as a raw status. Nothing reaches it today — every stage the schema
//: can hold is in one of the lists below — and it stays as the guard for the
//: day one is added and this control is not updated with it.
const STAGE_LABELS: Record<string, string> = {
  withdrawn: "Withdrawn",
  skip: "Skipped",
};

function statusOptions(current: string): OptionGroup[] {
  const known = [...SETTABLE, ...DECISIONS, ...EXITS].map(([value]) => value as string);
  const exits: Option[] =
    current && !known.includes(current)
      ? [
          [
            current,
            STAGE_LABELS[current] ?? current.charAt(0).toUpperCase() + current.slice(1),
          ] as const,
          ...EXITS,
        ]
      : [...EXITS];
  return [
    { label: "Stage", options: SETTABLE },
    { label: "You can say", options: DECISIONS },
    { label: "Closed", options: exits },
  ];
}




























function statusTone(status: string): "pass" | "neutral" | "pen" | "flag" {
  if (status === "offer") return "pass";
  if (CLOSED.has(status)) return "neutral";
  if (status === "responded" || status === "interview") return "flag";
  // `submission_failed` is unfinished work that needs the person, not a closed
  // record, so it reads as pen rather than neutral.
  if (status === "tailored" || status === "applied" || status === "submission_failed") return "pen";
  return "neutral";
}





const STAGE_RANK: Record<string, number> = {
  interested: 0,
  tailored: 1,
  // BETWEEN `tailored` AND `applied`, because that is where it belongs in time:
  // the application was tailored and an agent tried to file it. Ranking it 0
  // would sort a blocked application as though nobody had started.
  submission_failed: 1,
  applied: 2,
  responded: 3,
  interview: 4,
  offer: 5,
};

function rankOf(status: string): number {
  return STAGE_RANK[status] ?? 0;
}










interface ApplicationJob {
  id: string;
  title?: string;
  company?: string;
  location?: string;
  url?: string;


  posting_id?: string;

















  has_tailorable_description?: boolean;

  // WHETHER THE CRAWL STILL FINDS THIS ON THE EMPLOYER'S BOARD. Optional
  // because a backend that predates it sends neither, and `undefined` must
  // read as "not said" rather than as "expired" — see `ListingMark`.
  is_active?: boolean;
  last_seen_at?: string;
}

interface Application {
  id: string | number;
  job_id?: string;
  status?: string;
  notes?: string;
  //: Server-side detail, nested rather than top-level. `reason` is where the
  //: agent API records WHY a submission attempt failed — the difference between
  //: a captcha the person can solve in a minute and an email confirmation they
  //: have to go and click.
  data?: {
    reason?: string;
    manual?: boolean;
    manual_latex_saved?: boolean;
    manual_latex_saved_at?: string;
  };

  tailored_run_id?: string | null;



  run_status?: string | null;
  has_interview_prep?: boolean;
  job?: ApplicationJob | null;
  created_at?: string;
  submitted_at?: string | null;
  submission_source?: "reported" | "automatic" | "partner" | null;
}

interface WorkspaceState {
  applications?: Application[];
}

const RUNNING_STATUSES = new Set(["queued", "running"]);

function isTailoring(app: Application): boolean {
  return Boolean(app.tailored_run_id) && RUNNING_STATUSES.has(String(app.run_status));
}

function hasTailoredResume(app: Application): boolean {
  return Boolean(app.tailored_run_id) && String(app.run_status) === "completed";
}

function jobIdOf(app: Application): string {
  return app.job_id ?? app.job?.id ?? "";
}

// A row is selectable for batch tailoring exactly when its own "Tailor resume"
// button would be the next action: sitting at Interested, with a description to
// tailor against, and not already writing or finished.
function isSelectable(app: Application): boolean {
  if (String(app.status ?? "") !== "interested") return false;
  if (!jobIdOf(app)) return false;
  if (isTailoring(app) || hasTailoredResume(app)) return false;
  if (app.job?.has_tailorable_description === false) return false;
  return true;
}









export default function ApplicationsPage() {
  const queryClient = useQueryClient();
  const [filter, setFilter] = useState<SearchFilter>("");
  const [query, setQuery] = useState("");
  // WHICH STAGES TO SHOW. The register holds everything you have ever tracked,
  // and most days the question is narrower: what have I not sent yet? "pending"
  // is interested plus tailored, the two stages before anything has gone out.
  const [stageView, setStageView] = useState<StageView>("all");
  const wide = useMinWidth(1024);
  const watchedSince = useRef(Date.now());
  const { data, isPending, error } = useQuery({
    queryKey: ["applications"],
    queryFn: () => api<WorkspaceState>("/api/workspace/applications"),
    // Backed off as the run ages. This page is open while a tailoring run
    // finishes, which is minutes; `/api/workspace/applications` is not a cheap
    // endpoint (it serialises the whole workspace), so a flat 3s was the most
    // expensive poll in the product per request.
    refetchInterval: (query) => {
      const apps = (query.state.data as WorkspaceState | undefined)?.applications ?? [];
      if (!apps.some(isTailoring)) {
        watchedSince.current = Date.now();
        return false;
      }
      return pollInterval(watchedSince.current);
    },
  });

  const applications = data?.applications ?? [];
  const open = applications.filter((app) => !CLOSED.has(String(app.status)));
  const closed = applications.filter((app) => CLOSED.has(String(app.status)));
  // A filter chosen in the summary above selects the rows that summary counted
  // — one shared predicate, so the number and the list cannot disagree.
  const inView = STAGE_VIEWS[stageView];
  const staged = inView ? open.filter((app) => inView.includes(String(app.status ?? "interested"))) : open;
  const filtered = filter ? staged.filter((app) => matchesFilter(app, filter)) : staged;
  // THE SEARCH BOX READS THE WHOLE REGISTER, archive included. A person
  // typing a company name is looking for the entry, not for its stage, and
  // the one they remember is as likely to be closed as open; a search that
  // silently skipped the archive would report "nothing matches" for a job
  // that is right there under the fold.
  const searching = query.trim().length > 0;
  const shown = searching ? filtered.filter((app) => matchesQuery(app, query)) : filtered;
  const shownClosed = stageView !== "all" ? [] : searching ? closed.filter((app) => matchesQuery(app, query)) : closed;

  // THE MULTI-SELECT FOR BATCH TAILORING. The rows that can be picked are the
  // ones currently visible and waiting at Interested; the selection itself is a
  // set of job ids so it survives a filter change without silently dropping a
  // choice the user already made.
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const selectable = shown.filter(isSelectable);
  const selectableIds = new Set(selectable.map(jobIdOf));
  const allSelected = selectable.length > 0 && selectable.every((app) => selected.has(jobIdOf(app)));

  const toggleOne = (jobId: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(jobId)) next.delete(jobId);
      else next.add(jobId);
      return next;
    });
  };

  const toggleAll = () => {
    setSelected(allSelected ? new Set() : new Set(selectableIds));
  };

  // With no AI on SwiftFit's side, "Tailor N selected" hands the request to
  // the person's agent instead of starting runs nobody can write.
  const aiSettings = useAiSettings();
  const agentWrites = agentDoesTheWork(aiSettings.data);
  const [batchRequest, setBatchRequest] = useState<string | null>(null);

  const batchTailor = useMutation({
    mutationFn: () =>
      api<WorkspaceState & { failed?: { job_id: string; error?: string }[] }>(
        "/api/workspace/jobs/tailor-batch",
        { method: "POST", body: { job_ids: [...selected] } },
      ),
    onSuccess: (data) => {
      // The response carries the whole refreshed workspace, so the selected
      // rows flip to "Writing…" on this render rather than after a poll.
      if (data?.applications) queryClient.setQueryData(["applications"], data);
      void queryClient.invalidateQueries({ queryKey: ["runs", "tailoring"] });
      setSelected(new Set());
    },
  });

  // GROUPED BY WHERE EACH ONE STANDS, not one run of rows.
  //
  // The register was a single list in save order, so an entry at "offer" sat
  // between two nobody had touched and the one column that said which was
  // which was a stamp at the far right of the row. Reading "what is out with
  // an employer" meant scanning a dozen right-hand stamps and holding the
  // answer in your head.
  //
  // The stages are the same six the summary's chain draws, in the same order,
  // from the same `RANK` — so the chain across the head is a map of the
  // divisions underneath it rather than a second opinion about them.
  const groups = groupByStage(shown);

  return (
    <Page gap="snug">
      <PageHeader
        title="Applications"
        // NO DESCRIPTION. "Every job you have saved, and where each one
        // stands" is orientation copy on a page a person opens daily, and it
        // was already hidden below `sm:` for exactly that reason. The stage
        // divisions below say the same thing by being divisions.
        // NO ISSUE DATE. It printed `applications[0].created_at` — the moment
        // the first entry in the response happened to be saved — under the
        // word "Issued", which claimed the page was a document struck at that
        // time. It is not: it is a live register that changes whenever
        // anything in it moves, and the one date it could honestly carry
        // (now) is not worth a line.
        //
        // NO CONDITIONS BLOCK EITHER. "Open / Closed / Being written" counted
        // the same register the summary below counts, one line apart. Open is
        // the sum of the stage divisions and each one prints its own count;
        // closed is the archive fold's own head; and a row being written says
        // so itself, in the row.
        //
        // AND NO ACTION. The head carried "Export JSON" — a download of the
        // raw workspace, in a shape nothing else reads, in the one slot on the
        // page reserved for the thing a person came here to do. Whatever the
        // next action on this register is, it is on a row.
      >
        {/* COUNTED OVER EVERYTHING, including closed entries. A rejection is
            part of how the search went; dropping it would make the funnel
            improve every time something failed.

            THE FILTER FOLD THAT SAT UNDER THIS IS GONE. "Ready to tailor" and
            "Ready to send" were the Interested and Tailored divisions of the
            register under different names, and once the register is divided by
            stage a control that re-derives two of those divisions is a second
            way to ask a question the page already answers by its shape. The
            one reading no stage can express — how long something has been
            silent — survives as the "Next:" prompt inside the summary, which
            still narrows the list to it. */}
        {applications.length > 0 && (
          <SearchSummary applications={applications} filter={filter} onFilter={setFilter} />
        )}
      </PageHeader>

      {/* THE ONE WAY IN THAT IS NOT THE CORPUS. Shut on arrival, so it is a
          line of chrome above a register a person opens to read — but it is
          above rather than below, because a job you have just found is the
          reason you came to this page with something to DO. */}
      <AddByLink />

      {/* ABOVE THE REGISTER, NOT IN THE HEAD. It acts on the rows below it,
          the way the stage headings do; the head already carries the
          summary and this is not a summary. Shown once there is a register
          to search — on an empty page it would be a control over nothing. */}
      <div className="space-y-snug lg:flex lg:flex-wrap lg:items-center lg:gap-3 lg:space-y-0">
      {applications.length > 0 && (
        <div role="group" aria-label="Which stages to show" className="flex flex-wrap items-center gap-1">
          {STAGE_VIEW_LABELS.map(([key, label]) => (
            <Button
              key={key}
              variant="secondary"
              size="sm"
              aria-pressed={stageView === key}
              className={stageView === key ? "!border-pen !bg-pen-soft !text-pen" : ""}
              onClick={() => setStageView(key)}
            >
              {label}
            </Button>
          ))}
        </div>
      )}
      {applications.length > 0 && (
        <div className="relative lg:min-w-[18rem] lg:flex-1">
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape" && query) {
                event.preventDefault();
                setQuery("");
              }
            }}
            placeholder="Search by title, company, location…"
            aria-label="Search applications"
            autoComplete="off"
            enterKeyHint="search"
            className="h-10 w-full rounded-m border border-rule-strong bg-field-2 pl-3 pr-9 text-body text-ink transition-colors duration-(--duration-fast) placeholder:text-ink-4 hover:border-ink-3 [&::-webkit-search-cancel-button]:hidden"
          />
          {query && (
            <button
              type="button"
              onClick={() => setQuery("")}
              aria-label="Clear search"
              className="hit-target absolute inset-y-0 right-0 flex w-9 items-center justify-center text-ink-3 hover:text-ink"
            >
              <CloseIcon size={14} />
            </button>
          )}
        </div>
      )}

      {/* SELECT SOME AT ONCE. Appears only when there is something to select —
          the Interested rows that can be tailored. "Select all" scopes to what
          is on screen, so a search or stage filter narrows what it grabs. */}
      {selectable.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-m border border-rule bg-field-2 px-3 py-2">
          <label className="flex cursor-pointer items-center gap-2 text-body text-ink">
            <input
              type="checkbox"
              checked={allSelected}
              onChange={toggleAll}
              aria-label={`Select all ${selectable.length} ready to tailor`}
              className="size-4 shrink-0 accent-(--color-ink)"
            />
            Select all{" "}
            <span className="measured tabular-nums text-ink-3">{selectable.length}</span>
          </label>
          <span className="min-w-2 flex-1" />
          {selected.size > 0 && (
            <>
              <Button
                variant="primary"
                size="sm"
                disabled={batchTailor.isPending}
                onClick={() => {
                  if (!agentWrites) return batchTailor.mutate();
                  const jobs = selectable
                    .filter((app) => selected.has(jobIdOf(app)))
                    .map((app) => ({ id: jobIdOf(app), title: app.job?.title, company: app.job?.company }));
                  setBatchRequest(tailorRequest(jobs));
                }}
              >
                {batchTailor.isPending
                  ? "Starting…"
                  : `Tailor ${selected.size} selected`}
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setSelected(new Set())}>
                Clear
              </Button>
            </>
          )}
        </div>
      )}
      </div>
      {batchRequest && <AskYourAgent request={batchRequest} onClose={() => setBatchRequest(null)} />}
      {batchTailor.isError && (
        <Slip>{errorText(batchTailor.error, "Could not start tailoring.")}</Slip>
      )}
      {batchTailor.data?.failed && batchTailor.data.failed.length > 0 && (
        <p className="text-micro text-stamp">
          {batchTailor.data.failed.length} of the selected{" "}
          {batchTailor.data.failed.length === 1 ? "job" : "jobs"} couldn&apos;t start — try them
          again below.
        </p>
      )}

      {isPending && <SkeletonList rows={3} />}
      {error && <Slip>{errorText(error, "Could not load applications.")}</Slip>}

      {!isPending && applications.length === 0 && (
        // Wrapped only to carry the anchor: `EmptyState` takes a fixed set of
        // props, and this is the tour's second home for "where saved jobs go"
        // — the one a brand-new account actually sees.
        <div data-tour="applications-empty">
        <EmptyState title="Nothing here yet">
          Paste the link to a job you found — the input is above — to start
          tracking it and tailor a resume for it.
        </EmptyState>
        </div>
      )}

      {open.length > 0 && (
        <div className="space-y-snug">
          {/* Kept, and it is not a duplicate of the filter control: the control
              says WHICH rule is on, this says what the rule DID to the list you
              are looking at. Losing it would leave a register that had silently
              become shorter with the reason for it folded away in the head. */}
          {(filter || searching) && (
            // Announced, because a search box that narrows the list on every
            // keystroke gives a screen reader nothing to hear otherwise.
            <p className="text-meta text-ink-2" aria-live="polite">
              Showing <span className="measured tabular-nums text-ink">{shown.length}</span> of{" "}
              {open.length} open {open.length === 1 ? "entry" : "entries"}
              {searching && shownClosed.length > 0 && (
                <>
                  {" "}· <span className="measured tabular-nums text-ink">{shownClosed.length}</span>{" "}
                  in the archive below
                </>
              )}
            </p>
          )}
          {shown.length === 0 ? (
            searching ? (
              <EmptyState
                title={`Nothing open matches “${query.trim()}”`}
                action={
                  <Button variant="secondary" onClick={() => setQuery("")}>
                    Show all entries
                  </Button>
                }
              >
                {shownClosed.length > 0
                  ? `${shownClosed.length} closed ${shownClosed.length === 1 ? "entry matches" : "entries match"} — see the archive below.`
                  : "Try a different title, company, or location."}
              </EmptyState>
            ) : (
              <EmptyState
                title={stageView === "all" ? "Nothing matches that" : "Nothing in that view"}
                action={
                  stageView === "all" ? undefined : (
                    <Button variant="secondary" onClick={() => setStageView("all")}>
                      Show all stages
                    </Button>
                  )
                }
              >
                Those entries may all be closed out. Clear the filter to see the register.
              </EmptyState>
            )
          ) : wide ? (
            <ApplicationBoard
              groups={groups}
              selectableIds={selectableIds}
              selected={selected}
              onToggle={toggleOne}
              only={inView}
            />
          ) : (
            groups.map((group, position) => (
              <section
                key={group.key}
                aria-labelledby={`stage-${group.key}`}
                // The FIRST division only. The tour lights one stage — its
                // name, its count and its rows — rather than the whole
                // register, which at this page's height is a spotlight on
                // everything and therefore on nothing.
                data-tour={position === 0 ? "applications-register" : undefined}
              >
                {/* The count is the division's own, printed beside its name —
                    the question "how many am I waiting on" is asked of one
                    stage at a time, and a heading that does not answer it
                    sends the reader down the rows to count. */}
                <div className="flex items-baseline justify-between gap-2 border-b border-rule pb-1">
                  <h2 id={`stage-${group.key}`} className="font-display text-section text-ink">
                    {group.label}
                  </h2>
                  <span className="measured text-meta tabular-nums text-ink-3">
                    {group.rows.length}
                  </span>
                </div>
                <div className="mt-1.5 border border-rule bg-field">
                  <ul className="register divide-y divide-rule">
                    {group.rows.map((app) => {
                      const jobId = jobIdOf(app);
                      return (
                        <ApplicationRow
                          key={app.id}
                          app={app}
                          selectable={selectableIds.has(jobId)}
                          checked={selected.has(jobId)}
                          onToggle={() => toggleOne(jobId)}
                        />
                      );
                    })}
                  </ul>
                </div>
              </section>
            ))
          )}
        </div>
      )}

      {/* THE ARCHIVE CLOSES THE REGISTER FROM UNDERNEATH. It was in a side
          column, above the open entries on every phone, which put the things
          the user had finished with in front of the things they had not. Shut
          at every width: it is here so it can be FOUND, not so it competes. */}
      {closed.length > 0 && (searching ? shownClosed.length > 0 : true) && (
        // A search that lands in the archive opens the fold, so the match is
        // on screen rather than behind the one control on the page that hides
        // things; with no search the fold is left to the reader as before.
        <RegisterFold
          title={
            searching
              ? `${shownClosed.length} of ${closed.length} closed or skipped match`
              : `${closed.length} closed or skipped`
          }
          tone="quiet"
          open={searching ? true : undefined}
        >
          <ul className="register divide-y divide-rule border-t border-rule bg-field">
            {shownClosed.map((app) => (
              <ApplicationRow key={app.id} app={app} variant="archive" />
            ))}
          </ul>
        </RegisterFold>
      )}
    </Page>
  );
}








/* THE BOARD IS A WIDE-SCREEN VIEW OF THE SAME REGISTER. Below `lg` the stage
   sections stack as they always did; from `lg` they sit side by side as
   columns, each scrolling on its own, so the page itself does not scroll.
   It is chosen in JS rather than by hiding one of two renders in CSS so that
   only one copy of every row ever exists in the DOM (see `useMinWidth`). A stage is changed with
   the select on each card, not by dragging: a drag cannot be done from the
   keyboard and the select already is the one control for it. */
/* Columns that always exist, even empty, so the board reads as a pipeline. The
   rest (heard back, could not submit) appear only when something is in them. */
const BOARD_STAGES = ["interested", "tailored", "applied", "interview", "offer"] as const;

function ApplicationBoard({
  groups,
  selectableIds,
  selected,
  onToggle,
  only,
}: {
  only?: readonly string[] | null;
  groups: StageGroup[];
  selectableIds: Set<string>;
  selected: Set<string>;
  onToggle: (jobId: string) => void;
}) {
  const byKey = new Map(groups.map((group) => [group.key, group]));
  const columns: StageGroup[] = [];
  for (const [key, label] of OPEN_STAGES) {
    if (only && !only.includes(key)) continue;
    const group = byKey.get(key);
    if (group) columns.push(group);
    else if ((BOARD_STAGES as readonly string[]).includes(key)) columns.push({ key, label, rows: [] });
  }
  for (const group of groups) if (!columns.includes(group) && (!only || only.includes(group.key))) columns.push(group);
  return (
    <div
      className="grid h-[calc(100dvh-14rem)] min-h-[22rem] auto-cols-[minmax(13rem,1fr)] grid-flow-col gap-3 overflow-x-auto"
      data-tour="applications-register"
    >
      {columns.map((group) => (
        <section
          key={group.key}
          aria-labelledby={`stage-${group.key}`}
          className="flex min-h-0 flex-col rounded-m bg-field-3 p-2.5"
        >
          <div className="flex items-baseline justify-between gap-2 px-1 pb-2">
            <h2 id={`stage-${group.key}`} className="font-display text-meta font-semibold text-ink">
              {group.label}
            </h2>
            <span className="measured text-meta tabular-nums text-ink-3">{group.rows.length}</span>
          </div>
          <ul className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto">
            {group.rows.map((app) => {
              const jobId = jobIdOf(app);
              return (
                <ApplicationCard
                  key={app.id}
                  app={app}
                  selectable={selectableIds.has(jobId)}
                  checked={selected.has(jobId)}
                  onToggle={() => onToggle(jobId)}
                />
              );
            })}
            {group.rows.length === 0 && (
              <li className="rounded-m border border-dashed border-rule-strong px-3 py-4 text-micro text-ink-3">
                Nothing here yet.
              </li>
            )}
          </ul>
        </section>
      ))}
    </div>
  );
}

function ApplicationCard({
  app,
  selectable,
  checked,
  onToggle,
}: {
  app: Application;
  selectable: boolean;
  checked: boolean;
  onToggle: () => void;
}) {
  const job = app.job ?? null;
  const failureReason = String(app.data?.reason ?? "").trim();
  return (
    <li className="relative flex flex-col gap-2 rounded-m border border-rule bg-field px-3 py-2.5">
      <div className="min-w-0">
        <div className="flex items-start gap-2">
          {selectable && (
            <input
              type="checkbox"
              checked={checked}
              onChange={onToggle}
              aria-label={`Select ${job?.title || "this role"} for tailoring`}
              className="mt-1 size-4 shrink-0 cursor-pointer accent-(--color-ink)"
            />
          )}
          <h3 className="min-w-0 text-meta leading-snug font-medium text-ink">
            <PostingLink job={job} />
          </h3>
        </div>
        <p className="mt-0.5 text-micro text-ink-3">
          {[job?.company, job?.location].filter(Boolean).join(" · ") || "-"}
        </p>
        <SubmissionDate app={app} />
      </div>
      {String(app.status ?? "") === "submission_failed" && failureReason && (
        <p className="text-micro break-words text-ink-2" title={failureReason}>
          {failureReason}
        </p>
      )}
      <RowActions app={app} />
      <div className="[&_select]:w-full [&_select]:max-w-full">
        <StatusControl app={app} />
      </div>
    </li>
  );
}

type StageView = "all" | "pending" | "interested" | "tailored";

/* The statuses each view keeps. `all` is null: no narrowing. */
const STAGE_VIEWS: Record<StageView, readonly string[] | null> = {
  all: null,
  pending: ["interested", "tailored"],
  interested: ["interested"],
  tailored: ["tailored"],
};

const STAGE_VIEW_LABELS: ReadonlyArray<readonly [StageView, string]> = [
  ["all", "All"],
  ["pending", "Not sent yet"],
  ["interested", "Interested"],
  ["tailored", "Tailored"],
];

const OPEN_STAGES: ReadonlyArray<readonly [string, string]> = [
  ["interested", "Interested"],
  ["tailored", "Tailored"],
  // WITHOUT AN ENTRY HERE AN APPLICATION IN THIS STAGE IS INVISIBLE. The list is
  // built by iterating these groups, so an unlisted stage produces no group and
  // the row is rendered nowhere — not hidden behind a filter, absent. That is
  // the worst possible outcome for "we tried and could not submit": the person
  // has no way to see it, retry it, or do the one thing the block needs.
  ["submission_failed", "Could not submit"],
  ["applied", "Applied"],
  ["responded", "Heard back"],
  ["interview", "Interview"],
  ["offer", "Offer"],
];

interface StageGroup {
  key: string;
  label: string;
  rows: Application[];
}















function groupByStage(rows: Application[]): StageGroup[] {
  const groups = new Map<string, StageGroup>();
  for (const [key, label] of OPEN_STAGES) groups.set(key, { key, label, rows: [] });

  for (const app of rows) {
    const status = String(app.status ?? "interested");
    let group = groups.get(status);
    if (!group) {
      group = { key: status, label: status.charAt(0).toUpperCase() + status.slice(1), rows: [] };
      groups.set(status, group);
    }
    group.rows.push(app);
  }

  return [...groups.values()].filter((group) => group.rows.length > 0);
}



















const SUBMITTED_STAGES = new Set(["applied", "responded", "interview", "offer"]);

function SubmissionDate({ app }: { app: Application }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [date, setDate] = useState("");
  const status = String(app.status ?? "");
  const canEdit = SUBMITTED_STAGES.has(status) && Boolean(jobIdOf(app));
  const submitted = app.submitted_at;
  // A person's date-only report is stored at midnight UTC; slicing that date
  // avoids showing yesterday for someone west of UTC.
  const label = submitted
    ? app.submission_source === "reported"
      ? submitted.slice(0, 10)
      : new Date(submitted).toLocaleDateString()
    : "";
  const save = useMutation({
    mutationFn: (submitted_on: string) =>
      api<WorkspaceState>(`/api/workspace/jobs/${jobIdOf(app)}/select`, {
        method: "POST",
        body: { status, submitted_on, manual_status_change: false },
      }),
    onSuccess: (result) => {
      if (result.applications) queryClient.setQueryData(["applications"], result);
      setEditing(false);
    },
  });
  if (!submitted && !canEdit) return null;

  return (
    <div className="relative mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-meta text-ink-2">
      <span>
        {submitted
          ? `${app.submission_source === "partner" ? "Partner reported" : app.submission_source === "automatic" ? "Auto apply recorded" : "Reported applied"} · ${label}`
          : "Submission date not recorded"}
      </span>
      {canEdit && !editing && (
        <button type="button" className="hit-target text-pen underline underline-offset-2" onClick={() => {
          setDate(submitted?.slice(0, 10) ?? "");
          setEditing(true);
        }}>
          {submitted ? "Correct date" : "Add date"}
        </button>
      )}
      {canEdit && editing && (
        <form className="flex flex-wrap items-center gap-2" onSubmit={(event) => {
          event.preventDefault();
          if (date) save.mutate(date);
        }}>
          <label className="sr-only" htmlFor={`submitted-${app.id}`}>Actual submission date</label>
          <input id={`submitted-${app.id}`} type="date" required max={new Date().toISOString().slice(0, 10)}
            value={date} onChange={(event) => setDate(event.target.value)}
            className="hit-target border border-rule bg-field-2 px-2 text-ink" />
          <button type="submit" disabled={save.isPending} className="hit-target text-pen underline disabled:opacity-50">Save date</button>
          <button type="button" onClick={() => setEditing(false)} className="hit-target text-ink-3 underline">Cancel</button>
        </form>
      )}
      {save.error && <span role="alert" className="text-stamp">{errorText(save.error, "Could not save the submission date.")}</span>}
    </div>
  );
}

function ApplicationRow({
  app,
  variant = "register",
  selectable = false,
  checked = false,
  onToggle,
}: {
  app: Application;
  variant?: "register" | "archive";
  selectable?: boolean;
  checked?: boolean;
  onToggle?: () => void;
}) {
  const job = app.job ?? null;
  //: Why an agent could not submit this one. On the payload as `data.reason`,
  //: which is where the register nests server-side detail.
  const failureReason = String(app.data?.reason ?? "").trim();

  if (variant === "archive") return <ArchiveRow app={app} />;

  return (
    // ONE LINE ONCE THERE IS A LINE'S WORTH OF ROOM.
    // The row was two bands — identity and reading on the first, actions on the
    // second — with everything pinned to the left and right edges. At 1440 that
    // is roughly 800px of empty stock per entry on a page whose whole job is to
    // be read straight down. From `lg:` the three clusters share one line: what
    // it is, what you can do with it, where it stands.
    //
    // THREE CLUSTERS, NOT FOUR. The fourth was the grade tape, and it went with
    // the rest of the reranker's reading — see `ApplicationJob`.
    //
    // THE `order` SLOTS ARE THE SEQUENCE, and they were renumbered once, when
    // the blocked-submission note arrived and needed the slot between the job
    // and the controls. They are now 1 identity, 2 note, 3 actions, 4 stage —
    // contiguous on purpose, because a gap in a sequence is indistinguishable
    // from a mistake and this comment is the only place the order is explained.
    //
    // THREE LAYOUTS, ONE ELEMENT LIST. Wrapping does all of it — a child
    // carrying `w-full` starts a new line and gives it up at the width where
    // there is room to share one:
    //
    //   < 640   title / stage / actions, three lines. Sharing a 390px line with
    //           the stage control left the title about 110px, which set a real
    //           role name one word per line down six of them.
    //   640-1023 title and stage on a line, actions under it.
    //   >= 1024 all three clusters on one line, `order` slotting the actions
    //           between the title and the stage.
    //
    // `relative` and `group` are what let the title's link cover the row —
    // again, see `PostingLink`.
    <li className="group relative flex flex-wrap items-start gap-2 px-3 py-2.5 transition-colors duration-(--duration-fast) hover:bg-field-2 lg:flex-nowrap lg:items-center lg:gap-4">
      <div className="w-full min-w-0 sm:w-auto sm:flex-1">
        {/* THE TITLE STANDS ALONE. The verdict mark used to sit beside it and
            the evidence/blocker pair underneath — see `ApplicationJob` for why
            they are gone. The wrapper stays a flex row: it is what keeps a
            two-line role name aligned with the link overlay, and it is where
            anything that qualifies the TITLE would belong. */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          {selectable && (
            // `relative z-10` so the box sits above the title's link overlay and
            // stays clickable; the row itself is otherwise one big link.
            <span className="relative z-10 flex items-center">
              <input
                type="checkbox"
                checked={checked}
                onChange={onToggle}
                aria-label={`Select ${job?.title || "this role"} for tailoring`}
                className="size-4 shrink-0 cursor-pointer accent-(--color-ink)"
              />
            </span>
          )}
          <h3 className="text-body leading-snug font-medium text-ink">
            <PostingLink job={job} />
          </h3>
          {/* `relative`, like every other control on this row: the title's link
              overlay covers the whole row, and without it the mark's `title`
              tooltip is unreachable underneath. */}
          <span className="relative">
            <ListingMark job={job} />
          </span>
        </div>
        <p className="mt-0.5 text-meta text-ink-3">
          {[job?.company, job?.location].filter(Boolean).join(" · ") || "-"}
        </p>
        <SubmissionDate app={app} />
      </div>

      {/* WHY IT COULD NOT BE SUBMITTED, BETWEEN THE JOB AND THE CONTROLS.

          IT IS A CHILD OF THE ROW, NOT OF A CLUSTER. It was first written inside
          `StatusControl`, which lives in the `shrink-0` stage cluster — so it was
          a grandchild of the row, the `order` class on it did nothing, and it
          rendered inside the stage control's own stack. That is the bug this
          placement fixes; the class alone was never going to move it.

          THE SOURCE ORDER IS THE READING BELOW `lg:`, because the `order`
          classes only apply at that breakpoint. It was action-cluster-last,
          which put the buttons AFTER the stage control in the mobile stack; the
          actions cluster now precedes the stage in the source, so the reading is
          job, note, buttons, stage everywhere. From `lg:` the row is one line
          and the slots do the work: job (0 by default), note (2), actions (3),
          stage (4).

          `relative` because the title's link covers the whole row; without it
          this text sits under that overlay. `break-words` so a long token folds
          rather than widening the line. */}
      {String(app.status ?? "") === "submission_failed" && failureReason ? (
        <p
          className="relative w-full text-meta break-words text-ink-2 lg:order-2 lg:w-auto lg:flex-1"
          title={failureReason}
        >
          {failureReason}
        </p>
      ) : null}

      {/* A COLUMN, NOT A PUDDLE. This cluster used to be `lg:w-auto`, so its
          width was whatever its contents came to — and its contents differ per
          row ("Tailor resume" alone, versus "Tailor again" plus a link to the
          resume). Sitting between a flexing title and a right-pinned reading,
          that put the primary control of every row at a different x. Down a
          register of a dozen entries the one control you are hunting for was
          never twice in the same place. A fixed basis from `lg:` lines them up;
          `RowActions` owns everything inside it, notes included, so a failure
          message lands under its own button rather than in the run of links. */}
      <div className="relative w-full lg:order-3 lg:w-[12.5rem] lg:flex-none">
        <RowActions app={app} />
      </div>
      {/* WHERE IT STANDS, AND NOTHING ELSE. This cluster held a 128px grade
          tape as well; it is now the stage alone, which is the only reading on
          this row that the USER wrote.

          `relative` on every cluster that holds a control, so it stacks above
          the title link's overlay instead of underneath it. `shrink-0` stays:
          the stage control is a fixed-width select and must not be squeezed by
          a long role name sharing the line. */}
      <div className="relative flex shrink-0 items-center gap-2 lg:order-4">
        <StatusControl app={app} />
      </div>

    </li>
  );
}





















function ListingMark({ job }: { job: ApplicationJob | null }) {
  // ONLY AN EXPLICIT FALSE. `undefined` is a backend that does not send the
  // field, and the same reading the register already applies to
  // `has_tailorable_description`: not said is not the same as no.
  if (job?.is_active !== false) return null;

  // SAID, NOT ENFORCED — the same choice the public posting page makes, and for
  // the same reason: this is our crawl's opinion, delisting evidence varies
  // enormously by provider, and the user is the one holding the employer's own
  // page. So the row keeps its link, its stage control and its tailor button;
  // this only tells them what we last saw, and when.
  //
  // A DATE, NOT A TIMESTAMP, and `formatIssued` is deliberately not used here:
  // it carries hours and minutes, which is right for "you did this" and wrong
  // for a crawl sweep the reader has no reason to place to the minute. Matches
  // how the public posting page renders the same column.
  const seen = job.last_seen_at ? new Date(job.last_seen_at).toLocaleDateString() : "";
  return (
    <Mark
      tone="flag"
      title={
        `Our last check of this employer's board did not find this role` +
        (seen ? `. Last seen ${seen}` : "") +
        `. It may have been filled — the posting link is still theirs.`
      }
    >
      No longer listed
    </Mark>
  );
}


function PostingLink({ job }: { job: ApplicationJob | null }) {
  const title = job?.title || "Untitled role";
  // STRAIGHT TO THE SOURCE. This register is where the user acts on a saved
  // posting, so the title opens the employer/ATS URL carried by the JobRecord,
  // never our public copy. Invalid and non-http corpus values are deliberately
  // rendered as plain text rather than becoming executable links.
  const href = httpUrl(job?.url);
  if (!href) return <>{title}</>;

  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer noopener"
      // The visible text is the start of the accessible name, which is what
      // WCAG 2.5.3 asks for and what "Open<span class=sr-only> posting</span>"
      // could not deliver: name computation trims each text node, so that
      // construction announced itself as "Openposting".
      aria-label={`${title} (opens the posting in a new tab)`}
      // Read by the responsive audit, which cannot measure a pseudo-element
      // and would otherwise report the row's target as a 19px line of title
      // text. See the `data-stretched` branch in `e2e/responsive.spec.ts`.
      data-stretched=""
      className="after:absolute after:inset-0 hover:underline hover:underline-offset-2 focus-visible:underline"
    >
      {title}
      {/* WRAPPED IN AN INLINE SPAN, and it has to be. Every icon in the set
          carries `style={{ display: "block" }}` because they all live inside
          flex containers — an inline style, so no class can override it, and
          dropped straight into a heading it became its own line under the
          title on every row. */}
      <span className="ml-1 inline-flex translate-y-px text-ink-4 transition-colors group-hover:text-pen">
        <ExternalIcon size={12} />
      </span>
    </a>
  );
}












function ArchiveRow({ app }: { app: Application }) {
  const job = app.job ?? null;

  return (
    <li className="group relative px-3 py-2.5 transition-colors duration-(--duration-fast) hover:bg-field-2">
      <h3 className="line-clamp-2 text-meta leading-snug font-medium text-ink-2">
        <PostingLink job={job} />
      </h3>
      <p className="mt-0.5 line-clamp-1 text-micro text-ink-3">
        {[job?.company, job?.location].filter(Boolean).join(" · ") || "-"}
      </p>
      <SubmissionDate app={app} />
      {/* THE ARCHIVE GETS IT TOO. A rejected job that has since been filled is
          exactly the row somebody re-reads when they wonder whether they were
          too quick to dismiss it. */}
      <div className="relative mt-1 empty:mt-0">
        <ListingMark job={job} />
      </div>
      <div className="relative mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1">
        <StatusControl app={app} />
      </div>
    </li>
  );
}























function StatusControl({ app }: { app: Application }) {
  const queryClient = useQueryClient();
  const status = String(app.status ?? "interested");
  const jobId = app.job_id ?? app.job?.id ?? "";

  const move = useMutation({
    mutationFn: (next: string) =>
      api<WorkspaceState>(`/api/workspace/jobs/${jobId}/select`, {
        method: "POST",
        body: { status: next, manual_status_change: false },
      }),
    onSuccess: (data) => {
      // The endpoint answers with the whole refreshed workspace, so the chain
      // above re-counts on this render rather than after a round trip. That
      // movement is the point: changing a stage and watching the count shift is
      // what tells the user the register heard them.
      if (data?.applications) queryClient.setQueryData(["applications"], data);
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    },
  });

  const tone = statusTone(status);
  const TONES: Record<"pass" | "neutral" | "pen" | "flag", string> = {
    pass: "border-pass-border bg-pass-soft text-pass",
    neutral: "border-rule bg-field-2 text-ink-3",
    pen: "border-pen-border bg-pen-soft text-pen",
    flag: "border-flag-border bg-flag-soft text-flag",
  };

  if (!jobId) return <Mark tone={tone}>{status}</Mark>;

  return (
    <span className="inline-flex items-center gap-1.5">
      {/* A MARK YOU CAN CHANGE HAS TO LOOK LIKE ONE.
          `appearance-none` is what lets this keep the stamp's square hairlined
          face instead of the platform's rounded control, and it also removes
          the only thing saying the field is fillable. The chevron puts that
          back — inside the box, in the label's own ink, and `pointer-events-none`
          so it never eats the click it is advertising. */}
      <span className="relative inline-flex items-center">
        <select
          aria-label={`Stage for ${app.job?.title || "this application"}`}
          value={status}
          disabled={move.isPending}
          onChange={(event) => move.mutate(event.target.value)}
          className={
            "hit-target h-7 cursor-pointer appearance-none rounded-none border pr-6 pl-2 " +
            "font-display text-micro font-semibold tracking-wide uppercase " +
            "transition-colors duration-(--duration-fast) ease-(--ease-out-quart) " +
            "disabled:cursor-wait disabled:opacity-60 " +
            TONES[tone]
          }
        >
          {statusOptions(status).map((group) => (
            <optgroup key={group.label} label={group.label}>
              {group.options.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </optgroup>
          ))}
        </select>
        <ChevronDownIcon
          size={12}
          className="pointer-events-none absolute right-1.5 opacity-70"
        />
      </span>
      {move.error && (
        <span className="text-meta text-stamp">
          {errorText(move.error, "Could not change the stage.")}
        </span>
      )}
    </span>
  );
}
































function RowActions({ app }: { app: Application }) {
  const queryClient = useQueryClient();
  const job = app.job ?? null;
  const jobId = app.job_id ?? job?.id ?? "";
  const status = String(app.status ?? "interested");

  const aiSettings = useAiSettings();
  const agentWrites = agentDoesTheWork(aiSettings.data);
  const [asking, setAsking] = useState(false);
  const startTailoring = () => (agentWrites ? setAsking(true) : tailor.mutate());

  const tailor = useMutation({
    mutationFn: async () => {
      const started = await api<WorkspaceState>(`/api/workspace/jobs/${jobId}/tailor`, {
        method: "POST",
        // Required by the endpoint's payload model even though every field
        // defaults; an empty body is a 422 before the route runs. The route
        // then IGNORES it — `tailor_job_endpoint` binds the payload and never
        // reads it — so a status cannot be set on the way in. That is what the
        // second call below is for.
        body: {},
      });

      // WRITING A RESUME IS REACHING "TAILORED", AND IT SHOULD SAY SO NOW.
      //
      // The backend does promote, but only when the run COMPLETES
      // (`_promote_interested_application_after_tailor`), which is minutes
      // away — and it promotes only an entry still sitting at "interested".
      // So pressing Tailor left the row filed under Interested for the whole
      // run, which was survivable when the register was one flat list and is
      // not now that it is divided by stage: the entry you are watching being
      // written sits in the division for entries nobody has started.
      //
      // Worse, the promotion races its own run. The workflow marks the run
      // "completed" and the promotion happens after; the page stops polling
      // the moment it sees "completed", so a poll landing in that gap left the
      // stage at Interested until the next reload.
      //
      // Pressing the button is the explicit user action the backend's rule
      // asks for, so this is the same promotion made immediate. It NEVER moves
      // an entry backwards — anything already at applied/interview/offer keeps
      // its stage, which is the regression the decoupling exists to prevent.
      if (rankOf(status) >= rankOf("tailored")) return started;
      try {
        return await api<WorkspaceState>(`/api/workspace/jobs/${jobId}/select`, {
          method: "POST",
          // False, for the reason `StatusControl` gives: true would clear
          // `tailored_run_id` on a move back to interested, and this is not
          // that move.
          body: { status: "tailored", manual_status_change: false },
        });
      } catch {
        // The run is queued either way, and the backend promotes it when it
        // finishes. Reporting "could not start tailoring" because the stage
        // did not move would be a lie about the thing that did happen.
        return started;
      }
    },
    onSuccess: (data) => {
      // The response carries the whole refreshed workspace, so the row can flip
      // to "Writing…" on this render instead of waiting for the next poll.
      if (data?.applications) queryClient.setQueryData(["applications"], data);
      void queryClient.invalidateQueries({ queryKey: ["runs", "tailoring"] });
    },
  });

  // STOPPING A RUN. A queued run is cancelled outright. A running one only
  // gets a flag its worker acts on at the next checkpoint, so the response can
  // still say "running"; the row then says it is stopping instead of looking
  // as if the click did nothing. The refetch picks up the final status.
  const cancel = useMutation({
    mutationFn: () =>
      api<{ status?: string }>(`/api/agent/runs/${app.tailored_run_id}/cancel`, { method: "POST" }),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["applications"] });
      void queryClient.invalidateQueries({ queryKey: ["runs", "tailoring"] });
    },
  });
  const stopping = cancel.isSuccess && cancel.data?.status === "running";

  if (!jobId) return null;

  const running = isTailoring(app) || tailor.isPending;
  const done = hasTailoredResume(app);
  const failed = Boolean(app.tailored_run_id) && String(app.run_status) === "failed";
  // `undefined` means the server did not say — only an explicit false is a
  // posting known to be too thin to tailor against.
  const untailorable = job?.has_tailorable_description === false;
  // Filled ink only where the control is the next thing that should happen:
  // the application is not already out with an employer.
  const leading = rankOf(status) < rankOf("applied") ? "primary" : "secondary";

  return (
    <div className="flex flex-col items-start gap-1">
      <div className="flex items-center gap-1.5" data-tour="row-tailor">
        {running ? (
          <>
            <Button size="sm" className="w-[7.5rem]" loading disabled>
              {stopping ? "Stopping" : "Writing"}
            </Button>
            {/* Only once the server has a run to stop: between the click on
                Tailor and the first response there is no id to cancel. */}
            {app.tailored_run_id && !stopping && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => cancel.mutate()}
                disabled={cancel.isPending}
                title="Stop writing this resume"
              >
                Cancel
              </Button>
            )}
          </>
        ) : done ? (
          <>
            <Link
              // The run id, not a bare /tailor: that page defaults to the most
              // recent run, so after tailoring two postings the link from either
              // row opened whichever finished last.
              href={`/tailor?run=${app.tailored_run_id}` as Route}
              // The tour's evidence that `/tailor` has a document to show: this
              // link exists only for a COMPLETED run. See `requires` in
              // lib/tour.ts.
              data-tour="row-tailored"
              className={buttonClass(leading, "sm", "w-[7.5rem]")}
            >
              View resume
            </Link>
            {/* Demoted to an icon, and it keeps a real name for anyone who
                cannot see the glyph. Redoing a resume that already exists is
                the exception, and it costs a paid run. */}
            <Button
              // Bordered rather than `ghost`: a bare glyph beside a filled
              // button reads as decoration on the filled button, not as a
              // control of its own.
              variant="secondary"
              size="sm"
              className="w-8 px-0"
              onClick={startTailoring}
              title="Tailor this resume again"
              aria-label="Tailor again"
            >
              <RepeatIcon size={14} />
            </Button>
          </>
        ) : (
          <Button
            variant={untailorable ? "secondary" : leading}
            size="sm"
            className="w-[7.5rem]"
            onClick={startTailoring}
            disabled={untailorable}
            title={
              untailorable
                ? "This posting has too little description text to tailor against. Open it and paste the full JD instead."
                : undefined
            }
          >
            {failed ? "Tailor again" : "Tailor resume"}
          </Button>
        )}
      </div>

      {asking && (
        <AskYourAgent
          request={tailorRequest([{ id: jobId, title: job?.title, company: job?.company }])}
          onClose={() => setAsking(false)}
        />
      )}

      {untailorable && (
        <span className="text-micro text-ink-3">No job description saved yet.</span>
      )}

      {stopping && (
        <span className="text-micro text-ink-3">Stopping. This can take a few minutes.</span>
      )}

      {cancel.error && (
        <span className="text-micro text-stamp">{errorText(cancel.error, "Could not cancel.")}</span>
      )}

      {failed && !tailor.isPending && (
        <span className="text-micro text-stamp">Last tailoring run failed.</span>
      )}

      {/* A 402 is answered by the membership overlay, which is already over
          this page by the time the row re-renders. Repeating it here in red
          would tell the same news twice and file it under "broken". */}
      {tailor.error && (
        <span className="text-micro text-stamp">
          {errorText(tailor.error, "Could not start tailoring.")}
        </span>
      )}
    </div>
  );
}
