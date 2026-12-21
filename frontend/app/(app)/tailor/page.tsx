"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import Link from "next/link";
import type { Route } from "next";
import { useRouter, useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { pollInterval } from "@/lib/poll-interval";
import { ApiError, api, apiBlob } from "@/lib/api";
import { useMediaQuery } from "@/lib/use-media-query";
import { downloadBlob } from "@/lib/download";
import { resumeFileName } from "@/lib/resume-filename";
import { contactDetails, emptyResume, toSavePayload, type ResumeDraft } from "@/lib/resume-draft";
import { ResumeCanvas } from "@/components/tailor/resume-canvas";
import { PageMetrics, type LayoutState } from "@/components/tailor/layout-panel";
import { Button, Mark, Slip, buttonClass } from "@/components/ui/primitives";
import { CopyButton } from "@/components/ui/copy-button";
import { copyFileName, jobAndResumeText, jobDescriptionText, type CopyableJob } from "@/lib/copy-text";
import { Page, PageHeader, Section, EmptyState, SkeletonList, errorText } from "@/components/ui/layout";




interface RunSummary {
  id: string;



  kind?: string;
  status?: string;
  company?: string;
  role_title?: string;
  // The role part of this resume's filename, from the server: shortened and
  // made unique across the person's applications. See `lib/resume-filename`.
  file_role?: string;
  // THE EMPLOYER'S OWN PAGE FOR THIS POSTING. Already on the wire from both
  // run endpoints — the run has carried it since it was created — and simply
  // never read here, which left the one page you sit on while applying with no
  // way to reach the form you are applying on.
  job_url?: string;
  error?: string;
  created_at?: string;
}

interface RunResult {
  latex?: string;



  resume?: ResumeDraft;
  manual_latex_saved?: boolean;
  layout?: Partial<LayoutState>;



  estimated_pages?: number;

  estimated_page_count?: number;


  page_count_uncertain?: boolean;

  page_budget?: number;



  over_budget?: boolean;
  under_filled?: boolean;

  // THE MEASURED VERDICT, beside the estimate fields above rather than
  // replacing them. `page_verdict` renders the document and reads the page
  // tree, so these are measurements: the count, how much of the final page's
  // usable height is occupied, and the server's own "does this meet the bar".
  // Legacy runs carry none of them, which is what keeps their caption honest
  // about being an estimate. See `ResumeCanvas`.
  measured_page_count?: number;
  last_page_fill_ratio?: number;
  density_satisfied?: boolean;
  within_bounds?: boolean;
  measurement_supported?: boolean;
  available_sections?: string[];

  // WHAT THE RUN'S OWN GATE SAID ABOUT THE PAGE, in its own words. A run that
  // misses the density floor still ships — the resume, the LaTeX and every call
  // behind it are kept — and the diagnosis lands here so this surface can show
  // it without reading the event log. Empty on a page that passed, and absent
  // entirely on runs that predate the field, which is why it is optional.
  warnings?: string[];
}

interface RunDetail extends RunSummary {
  // THE SAVED JOB THIS RESUME WAS WRITTEN FOR, and the stage it is filed
  // under. Neither is on the run itself — a run carries the company and the
  // role title as free text — so both come off the application that points at
  // this run.
  //
  // BOTH ENDPOINTS THAT DESCRIBE A RUN SEND THEM, and that is load-bearing
  // rather than incidental: `adopt` writes every mutation's response over this
  // whole cache entry, so a field the status poll had and a save response
  // lacked did not merely go stale, it went BLANK. That is what made "Mark as
  // applied" disappear the moment anybody edited the document. Pinned by
  // `test_the_two_descriptions_of_a_run_agree` on the server side.
  //
  // Still optional: a run whose application has been deleted reports an empty
  // pair, which is why every use below is guarded rather than assumed.
  job_id?: string;
  application_status?: string;
  result?: RunResult;
  has_result?: boolean;
  events?: { sequence?: number }[];
  events_after?: number;
}

const RUNNING_STATUSES = new Set(["queued", "running"]);


const DONE = "completed";




const DEFAULT_LAYOUT: LayoutState = {
  section_order: [],
  hidden_sections: [],
  margin_vertical_in: 0.5,
  margin_horizontal_in: 0.5,
  font_size_pt: 10,
  line_spacing: 1,
  pins: {},
};

/* ONLY A DESTINATION A BROWSER CAN OPEN.
   A resume tailored against a pasted job description has either no URL at all
   or the `agent://manual-jd/...` placeholder the corpus mints for a posting
   with no page of its own. Both are dead ends dressed as a way out, so neither
   gets a link. */
function externalUrl(value: string): string {
  return /^https?:\/\//i.test(value) ? value : "";
}

function runLabel(run: RunSummary): string {
  const job = [run.role_title, run.company].filter(Boolean).join(" · ");
  const when = run.created_at ? new Date(run.created_at).toLocaleString() : run.id.slice(0, 8);
  const label = job ? `${job} · ${when}` : when;
  return run.status && run.status !== DONE ? `${label} (${run.status})` : label;
}







const AUTOSAVE_IDLE_MS = 900;


/* THE STAGES THAT MEAN THIS RESUME HAS ALREADY GONE OUT.
   Not a rank table: the only question this page asks of a stage is whether the
   application is already with an employer, and these four are the register's
   own answer to it. An entry at "rejected" or "discarded" is deliberately NOT
   here — a job you passed on and then changed your mind about is still one you
   can apply to, and the register treats those exits as reversible. */
const SENT_STAGES: Record<string, string> = {
  applied: "Applied",
  responded: "Responded",
  interview: "Interview",
  offer: "Offer",
};





function layoutFrom(result: RunResult | undefined): LayoutState {
  return { ...DEFAULT_LAYOUT, pins: {}, ...(result?.layout ?? {}) };
}





















export default function TailorPage() {
  return (
    <Suspense
      fallback={
        <Page>
          <PageHeader title="Tailor" />
          <SkeletonList rows={1} />
        </Page>
      }
    >
      <TailorWorkspace />
    </Suspense>
  );
}

function TailorWorkspace() {
  const queryClient = useQueryClient();
  // Applications links here as /tailor?run=<id>, so its "View resume"
  // lands on the resume for THAT job rather than on whatever ran most
  // recently — which, after tailoring two postings, is a coin flip.
  const requestedId = useSearchParams().get("run") ?? "";
  /* A PICK IS TIED TO THE LINK IT WAS MADE UNDER.
     Changing the query string does not remount this page, so a run picked here
     used to outlive the URL that was showing when it was picked: pick a run,
     then follow a fresh /tailor?run=<other> link, and the picked run kept
     winning — the page answered a request for one job with another job's
     resume, and the Mark applied button underneath it pointed at that other
     job's register entry. Storing the link alongside the pick retires the pick
     the moment the link moves, with no effect and no intermediate render on
     the wrong run. */
  const [pick, setPick] = useState({ link: requestedId, id: "" });
  const chosenId = pick.link === requestedId ? pick.id : "";
  const setChosenId = (id: string) => setPick({ link: requestedId, id });
  // Small screens show ONE pane. The document is the default; the PDF is a
  // deliberate act, because compiling it pulls a multi-megabyte WASM TeX build
  // that a phone should never download by accident.
  const [mobilePane, setMobilePane] = useState<"edit" | "preview">("edit");
  const [resume, setResume] = useState<ResumeDraft>(emptyResume());
  const [layout, setLayout] = useState<LayoutState>(DEFAULT_LAYOUT);
  const [latex, setLatex] = useState("");
  const [pdfUrl, setPdfUrl] = useState("");
  const [compiling, setCompiling] = useState(false);


  const [logs, setLogs] = useState("");
  const objectUrl = useRef<string>("");
  const eventCursor = useRef({ runId: "", sequence: 0 });



  const savedResume = useRef<string>("");
  const savedLayout = useRef<string>("");


  const compiledFrom = useRef<string>("");
  const compileTicket = useRef(0);

  // The preview pane is a real pane on a wide screen and a tab everywhere
  // else. It decides whether compiling is allowed to happen on its own:
  // pulling a multi-megabyte WASM TeX build is a deliberate act on anything
  // narrow, so there it waits until the user asks for the PDF.
  //
  // 1280, NOT 1024, and it must stay equal to the split below. At 1024 the
  // shell gives this page 976px; the 24rem preview, the gutter and the drag
  // margin left the canvas ~540px, which scaled an 8.5in page to 66% — a 10pt
  // resume rendered at about 6.6pt, in the editor whose whole claim is that it
  // shows the document at size. Worse, the two numbers disagreeing would start
  // a multi-megabyte download at a width that no longer shows the pane.
  const wide = useMediaQuery("(min-width: 1280px)");
  const previewVisible = wide || mobilePane === "preview";

  // When this page started watching a run, for the backoff. A tailoring run
  // takes minutes, so it spends nearly all of its life on the slow step —
  // which is the point: two queries at a flat 3s is 40 requests a minute per
  // person, almost all of them returning what the previous one returned.
  const watchedSince = useRef(Date.now());

  const runs = useQuery({
    queryKey: ["runs", "tailoring"],
    queryFn: () => api<{ runs?: RunSummary[] }>("/api/agent/runs?kind=tailoring"),
    refetchInterval: (query) => {
      const list = (query.state.data as { runs?: RunSummary[] } | undefined)?.runs ?? [];
      const running = list.some(
        (run) => run.kind === "tailoring" && RUNNING_STATUSES.has(String(run.status)),
      );
      if (!running) {
        watchedSince.current = Date.now();
        return false;
      }
      return pollInterval(watchedSince.current);
    },
  });

  const tailoringRuns = (runs.data?.runs ?? []).filter((run) => run.kind === "tailoring");
  // An explicit pick wins over the link, the link wins over "most recent".
  const selectedId = chosenId || requestedId || tailoringRuns[0]?.id || "";
  /* A LINK NAMES ITS RUN; THE LIST ONLY DESCRIBES IT.
     `/api/agent/runs` returns the thirty most recent, and this used to resolve
     a linked run by searching that page — so the thirty-first tailored resume
     onwards fell through to `tailoringRuns[0]`, and "View resume" on an older
     application opened the newest one instead, for a different job. The run id
     is enough to load the run: the list supplies the picker and the label when
     it happens to contain the run, and a run it does not reach is opened from
     its id alone rather than quietly swapped for another. */
  const listed = tailoringRuns.find((run) => run.id === selectedId);
  const selected: RunSummary | undefined =
    listed ?? (selectedId ? { id: selectedId } : undefined);

  // The LaTeX/resume itself only exists on the single-run endpoint. The list
  // has no `result` at all, so reading the resume off it — as this page once
  // did — showed an empty editor for a run that had produced a full resume.
  const detail = useQuery({
    queryKey: ["run", selected?.id],
    queryFn: async () => {
      const runId = selected?.id ?? "";
      if (eventCursor.current.runId !== runId) {
        eventCursor.current = { runId, sequence: 0 };
      }
      const previous = queryClient.getQueryData<RunDetail>(["run", runId]);
      const knownStatus = String(previous?.status ?? selected?.status ?? "");
      const includeResult = !RUNNING_STATUSES.has(knownStatus);
      const data = await api<RunDetail>(
        `/api/agent/runs/${runId}/status?include_result=${includeResult}&after_sequence=${eventCursor.current.sequence}`,
      );
      eventCursor.current.sequence = Math.max(
        eventCursor.current.sequence,
        Number(data.events_after ?? 0),
        ...(data.events ?? []).map((event) => Number(event.sequence ?? 0)),
      );
      return {
        ...previous,
        ...data,
        result: data.result ?? previous?.result,
        events: [...(previous?.events ?? []), ...(data.events ?? [])],
      };
    },
    enabled: Boolean(selected?.id),
    refetchInterval: (query) => {
      const run = query.state.data as RunDetail | undefined;
      if (run && RUNNING_STATUSES.has(String(run.status))) {
        return pollInterval(watchedSince.current);
      }
      // The terminal status poll intentionally omitted the large result. One
      // immediate final request hydrates it, then polling stops.
      if (run?.has_result && !run.result) return 50;
      return false;
    },
  });

  const status = String(detail.data?.status ?? selected?.status ?? "");
  const running = RUNNING_STATUSES.has(status);
  const result = detail.data?.result;
  const generatedLatex = result?.latex ?? "";
  const hasBuilder = Boolean(result?.resume);
  const locked = Boolean(result?.manual_latex_saved);
  // The run's own diagnoses, and only the ones with something to say. A legacy
  // run carries no `warnings` key at all and a passing page carries an empty
  // list, so both resolve to nothing rendered rather than to a blank banner.
  const warnings = (result?.warnings ?? []).filter((warning) => warning.trim() !== "");
  // Read off the run detail rather than the register: this page never loads the
  // register, and `/api/workspace/applications` serialises the whole workspace to
  // answer two fields. The status endpoint carries both because it already
  // joins the application that points at this run.
  const jobId = String(detail.data?.job_id ?? "");
  const applicationStatus = String(detail.data?.application_status ?? "");

  // WHAT THE HEAD IS FOR ON A FINISHED RUN.
  // ------------------------------------------------------------------
  // Applying is a run-level action, not a preview-pane action. Keeping it in
  // the preview made it disappear on every narrow screen whose default pane
  // is Edit. The head is common to both panes, so the action stays reachable
  // whether the run came from Applications or was selected here.
  //
  // Two things go there, in the order the errand runs: the posting, which is
  // where the application is actually made, and then the stage move that
  // records having made it. Either can be missing — a resume tailored against
  // a pasted JD has no page to open, and one whose register entry has since
  // been deleted has nothing to move — so each is guarded on its own.
  //
  // A direct link already chose its run, so its picker stays out unless there
  // is no posting and no saved job behind the requested run. On a plain visit
  // the picker remains beside the action so changing runs stays possible.
  const linkedVisit = Boolean(requestedId);
  const postingUrl = externalUrl(String(detail.data?.job_url ?? selected?.job_url ?? ""));
  // WHAT EVERY DOWNLOAD IS NAMED FROM. The run detail first: it loads for any
  // run, while the list holds only the thirty newest, so a resume opened by
  // link from further back had no company and no role and downloaded as a bare
  // `Resume_{First}.pdf`. Both run endpoints send `file_role`, so an edit (which
  // writes its response over the detail) cannot blank it.
  const fileCompany = String(detail.data?.company || selected?.company || "");
  const fileRole = String(detail.data?.file_role || selected?.file_role || "");
  const applyInHead = Boolean(jobId);
  const postingInHead = linkedVisit && Boolean(postingUrl);
  const pickerInHead =
    !linkedVisit || (!applyInHead && !postingInHead && !detail.isPending);

  /* The open run always appears in its own picker. Past the list's thirty a
     linked run is not in `tailoringRuns`, and a select whose value matches no
     option falls back to rendering the first one — which would name a
     different job above the resume actually on screen. */
  const pickerRuns =
    listed || !selected
      ? tailoringRuns
      // `selected` LAST: it is the only one of the two guaranteed to carry the
      // id, and the detail query is what supplies the company and role the
      // label is made of.
      : [{ ...detail.data, ...selected }, ...tailoringRuns];

  // Reset local drafts whenever a different run is selected, or a run this
  // page is watching finishes. Edits survive a poll that returns the same
  // data, because the dependency is the VALUE, not the response object.
  useEffect(() => {
    setLatex(generatedLatex);
  }, [selected?.id, generatedLatex]);

  useEffect(() => {
    if (!result?.resume) return;
    setResume(result.resume);
    // The baseline autosave compares against. Seeded here rather than at the
    // mutation, so a run loaded fresh does not immediately save itself back.
    savedResume.current = JSON.stringify(toSavePayload(result.resume));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id, result?.resume]);

  useEffect(() => {
    const next = layoutFrom(result);
    setLayout(next);
    savedLayout.current = JSON.stringify(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selected?.id, result?.layout]);

  useEffect(
    () => () => {
      if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
    },
    [],
  );

  function adopt(data: RunDetail) {
    queryClient.setQueryData(["run", selected?.id], data);
  }

  const saveResume = useMutation({
    mutationFn: () => api<RunDetail>(`/api/agent/runs/${selected?.id}/resume`, {
      method: "POST",
      body: { resume: toSavePayload(resume) },
    }),
    onSuccess: (data) => {
      // What the server now holds. Without this the response re-enters `resume`
      // through the sync effect, looks like a fresh edit, and saves again —
      // forever.
      savedResume.current = JSON.stringify(toSavePayload(resume));
      adopt(data);
      void queryClient.invalidateQueries({ queryKey: ["runs", "tailoring"] });
    },
  });

  const saveLayout = useMutation({
    /* PINS ONLY, NEVER THE PANEL.
       This used to post the whole layout object, and the server read every
       number it was sent as a number the reader had chosen — so reordering a
       section (which goes through this same save) stamped the margins, type
       size and leading as hand-set and opted the resume out of every future
       re-fit. What is sent now is the structure plus whatever the reader
       actually pinned; everything else is derived from the document on the
       far side, which is the only place that knows how long it is. */
    mutationFn: () => api<RunDetail>(`/api/agent/runs/${selected?.id}/layout`, {
      method: "POST",
      body: {
        section_order: layout.section_order,
        hidden_sections: layout.hidden_sections,
        ...(layout.pins ?? {}),
      },
    }),
    onSuccess: (data) => {
      savedLayout.current = JSON.stringify(layout);
      adopt(data);
    },
  });

  /* GIVING THE PAGE METRICS BACK TO THE FITTER.
     Sends the reader's structure — their section order and whatever they hid —
     and lets the server derive the four numbers, so the sliders currently
     reading a two-page layout do not get a vote. `adopt` pulls the fitted
     values back into the panel, which is what moves the sliders on screen. */
  const fitToBudget = useMutation({
    mutationFn: () => api<RunDetail>(`/api/agent/runs/${selected?.id}/layout`, {
      method: "POST",
      body: {
        section_order: layout.section_order,
        hidden_sections: layout.hidden_sections,
        fit: true,
      },
    }),
    onSuccess: (data) => {
      adopt(data);
      savedLayout.current = JSON.stringify(data.result?.layout ?? layout);
    },
  });

  /* THE PROOF FOLLOWS THE EDITOR.
     ------------------------------------------------------------------
     Editing used to be three deliberate acts — change something, press Save,
     press Compile — and the PDF beside the document was whatever you last
     asked for. So the thing on screen and the thing that downloaded were
     routinely different documents, which is indistinguishable from a rendering
     bug and was reported as one.

     Now an edit saves itself, the save rebuilds the LaTeX server-side, and the
     new LaTeX compiles. The PDF is not a snapshot you request; it is the
     current document, always, and `pdfStale` below is how the UI admits the
     seconds where it is catching up. */

  useEffect(() => {
    if (!selected?.id || !hasBuilder || locked) return;
    const payload = JSON.stringify(toSavePayload(resume));
    // A poll returning the same document, or the initial load, must not POST.
    if (payload === savedResume.current) return;
    const timer = setTimeout(() => saveResume.mutate(), AUTOSAVE_IDLE_MS);
    return () => clearTimeout(timer);
    // `saveResume` is recreated every render; depending on it would restart the
    // timer continuously and nothing would ever save.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resume, selected?.id, hasBuilder, locked]);

  useEffect(() => {
    if (!selected?.id || !hasBuilder || locked) return;
    const payload = JSON.stringify(layout);
    if (payload === savedLayout.current) return;
    const timer = setTimeout(() => saveLayout.mutate(), AUTOSAVE_IDLE_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout, selected?.id, hasBuilder, locked]);






















  useEffect(() => {
    // Only once the preview is on screen: building a PDF nobody is looking
    // at is wasted work.
    if (!previewVisible || !latex || latex === compiledFrom.current) return;
    void compile(latex);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [latex, previewVisible]);



  const pdfStale =
    hasBuilder &&
    !locked &&
    (saveResume.isPending ||
      saveLayout.isPending ||
      JSON.stringify(toSavePayload(resume)) !== savedResume.current ||
      (Boolean(latex) && latex !== compiledFrom.current));

  // NOTHING SAVES LATEX ANY MORE. The Advanced tab is gone, so
  // `POST .../latex` has no caller and `manual_latex_saved` can no longer
  // become true. The flag is still READ — historical runs carry it and stay
  // locked out of structured editing — but the set of locked runs can now only
  // shrink. `latex` itself is still live: the backend rebuilds it on every
  // structured save, and it is what compiles and downloads.









  async function renderPdf(source: string): Promise<Blob> {
    // Every PDF comes off the server renderer, which draws from the saved
    // document; `source` only tells the caller which version it asked for.
    void source;
    if (!selected?.id) throw new Error("There is no tailored resume to render yet.");
    return apiBlob(`/api/agent/runs/${selected.id}/resume.pdf`);
  }

  async function compile(source: string) {
    const ticket = ++compileTicket.current;
    setCompiling(true);
    setLogs("");
    try {
      const blob = await renderPdf(source);
      if (ticket !== compileTicket.current) return;
      if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
      objectUrl.current = URL.createObjectURL(blob);
      compiledFrom.current = source;
      setPdfUrl(objectUrl.current);
      // A COMPILE THAT FAILS IS THE INTERESTING ONE. The preview and the PDF
      // are meant to be the same document, and a LaTeX error is the user
      // watching that promise break — so the outcome is recorded either way and
      // the failure rate is readable. The log is NOT sent: it contains the
      // resume.
    } catch (error) {
      if (ticket !== compileTicket.current) return;
      setLogs(error instanceof Error ? error.message : "Compilation failed.");
    } finally {
      if (ticket === compileTicket.current) setCompiling(false);
    }
  }

  async function download(source: string) {
    try {
      const blob = await renderPdf(source);
      // The end of the line. Everything upstream of this — the corpus, the
      // ranking, the reranker, the tailoring run — exists to produce a file
      // somebody keeps, and until now nothing recorded whether anybody ever did.
      downloadBlob(blob, resumeFileName(resume.name, fileCompany, "pdf", fileRole));
    } catch (error) {
      setLogs(error instanceof Error ? error.message : "Compilation failed.");
    }
  }













  /* THE SOURCE, FOR THE READER WHO ASKS FOR IT.
     `result.latex` is a COMPLETE `article` document — `\documentclass`
     through `\end{document}`, and nothing in it outside `geometry`,
     `hyperref` and `helvet` — so what lands compiles anywhere, on
     Overleaf or a local TeX, with no part of this app around it.

     COPIED RATHER THAN DOWNLOADED, because of where it goes. Nobody opens a
     .tex in a text editor to read it; they paste it into an Overleaf project,
     and a download put a file in ~/Downloads to be opened, selected and copied
     first. The file is still the fallback when the clipboard refuses — see
     `CopyButton` — so this takes nothing away.

     No network call and no compile: the string is already on the page, and it
     is the same one the preview was built from. It also needs no `locked`
     guard, unlike Word — for a hand-edited run the TeX IS the resume, and
     that is the one run where a reader most wants it back. */
  function saveTex(source: string) {
    downloadBlob(
      new Blob([source], { type: "application/x-tex" }),
      resumeFileName(resume.name, fileCompany, "tex", fileRole),
    );
  }

  /* THE RESUME AS TEXT, FOR THE FORM AT THE END OF THE APPLICATION.
     Rendered by the server from the same document plan the PDF and the Word
     file are set from, so the sections the reader reordered or hid are
     reordered and hidden here too. Doing it in the browser would have been a
     fourth renderer with its own opinion about the document, which is the
     thing this codebase already paid for once. */
  async function tailoredText(): Promise<string> {
    if (!selected?.id) return "";
    const blob = await apiBlob(`/api/agent/runs/${selected.id}/resume.txt`);
    return blob.text();
  }

  /* THE JOB THIS RESUME WAS WRITTEN FOR, AS TEXT - alone, or under the resume.
     Where an application goes next is a textarea, a chat window, or a message
     to somebody, and those take text. "Copy JD" is the posting with a header
     naming the job; "Copy JD + resume" is the whole application in one paste.
     Fetched on click: this page never loads the description otherwise. */
  async function jobForCopy(): Promise<{ job: CopyableJob; description: string }> {
    if (!jobId) throw new Error("This run is not linked to a saved job.");
    const body = await api<{ title?: string; company?: string; url?: string; description?: string }>(
      `/api/workspace/jobs/${jobId}/description`,
    );
    const description = String(body.description ?? "").trim();
    if (!description) throw new Error("No job description is saved for this job.");
    return { job: { title: body.title, company: body.company, url: body.url }, description };
  }

  async function jdText(): Promise<string> {
    const { job, description } = await jobForCopy();
    return jobDescriptionText(job, description);
  }

  async function jdAndResumeText(): Promise<string> {
    const [{ job, description }, resume] = await Promise.all([jobForCopy(), tailoredText()]);
    return jobAndResumeText(job, description, resume);
  }

  function saveJdText(what: "jd" | "jd-resume") {
    return (text: string) =>
      downloadBlob(
        new Blob([text], { type: "text/plain;charset=utf-8" }),
        copyFileName({ title: selected?.role_title, company: selected?.company }, what),
      );
  }

  function saveText(text: string) {
    downloadBlob(
      new Blob([text], { type: "text/plain;charset=utf-8" }),
      resumeFileName(resume.name, fileCompany, "txt", fileRole),
    );
  }

  async function downloadDocx() {
    if (!selected?.id) return;
    try {
      const blob = await apiBlob(`/api/agent/runs/${selected.id}/resume.docx`);
      downloadBlob(blob, resumeFileName(resume.name, fileCompany, "docx", fileRole));
    } catch (error) {
      setLogs(error instanceof Error ? error.message : "Could not build the Word file.");
    }
  }

  /* THE ONE CASE A LINK CANNOT BE HONOURED.
     Not "the list does not reach it" — the list is capped and reaching past it
     is now the normal path — but the run itself being gone or belonging to
     somebody else, which the status endpoint answers with a 404. Then there is
     no resume to show, and saying so is the whole response: this page must not
     put a different job's resume under a heading the reader asked for by id. */
  const requestedMissing =
    Boolean(requestedId) &&
    chosenId === "" &&
    detail.error instanceof ApiError &&
    detail.error.status === 404;

  return (
    <Page>
      <PageHeader
        title="Tailor"
        // NOT the editing instructions. Those are stated on the editor itself,
        // twelve lines below, and stating them here too printed the same three
        // sentences twice in a row at every width from `sm:` up — where the
        // head's description is visible. It also still advertised a raw-LaTeX
        // tab that a builder run no longer offers. The head says what the
        // surface IS; the editor says how to use it.
        description="The resume this run wrote for one posting, and the document the PDF prints."
        actions={
          applyInHead || postingInHead || pickerInHead ? (
            <>
              {pickerInHead && pickerRuns.length > 0 && (
                <select
                  aria-label="Tailoring run"
                  value={selected?.id ?? ""}
                  onChange={(event) => setChosenId(event.target.value)}
                  className="h-9 max-w-[22rem] truncate border border-rule bg-field px-3 text-meta transition-colors duration-(--duration-base) hover:border-rule-strong"
                >
                  {pickerRuns.map((run) => (
                    <option key={run.id} value={run.id}>
                      {runLabel(run)}
                    </option>
                  ))}
                </select>
              )}
              {postingInHead && (
                /* A PLAIN ANCHOR, and a new tab. The destination is the
                   employer's site, so there is no client-side transition to be
                   had — and the reader is mid-errand on this page, with a
                   document they may still be editing. Taking the tab away from
                   them to show a job ad they have already read is the one way
                   this link could make things worse. */
                <a
                  href={postingUrl}
                  target="_blank"
                  rel="noreferrer noopener"
                  className={buttonClass("secondary", "md")}
                >
                  Open the posting
                </a>
              )}
              {applyInHead && <MarkApplied jobId={jobId} status={applicationStatus} />}
            </>
          ) : undefined
        }
      />

      {runs.isPending && <SkeletonList rows={1} />}
      {runs.error && <Slip>{errorText(runs.error, "Could not load tailoring runs.")}</Slip>}

      {requestedMissing && (
        <Slip tone="flag">
          That tailored resume is no longer available. It may have been deleted.
        </Slip>
      )}

      {!runs.isPending && tailoringRuns.length === 0 && !requestedId && (
        <EmptyState
          title="No tailored resume yet"
          action={
            <Link href={"/applications" as Route}>
              <Button variant="primary">Open applications</Button>
            </Link>
          }
        >
          Save a job, then press Tailor resume on it.
        </EmptyState>
      )}

      {selected && running && (
        // A run in flight has no LaTeX yet, and an empty editor is the worst
        // way to say so — it reads as a resume that came out blank.
        <Slip tone="pen">
          This resume is still being written. The page updates on its own when it is done.
        </Slip>
      )}

      {selected && !running && (status === "failed" || status === "cancelled") && (
        <Slip>
          {status === "cancelled"
            ? "This tailoring run was cancelled."
            : errorText(
                detail.data?.error ? new Error(detail.data.error) : null,
                "This tailoring run failed.",
              )}
        </Slip>
      )}

      {selected && !running && status === DONE && !generatedLatex && !detail.isPending && (
        <Slip tone="flag">This run finished without producing a resume. Try tailoring again.</Slip>
      )}

      {detail.error && !requestedMissing && (
        <Slip>{errorText(detail.error, "Could not load this resume.")}</Slip>
      )}

      {selected && !running && (generatedLatex || latex) && (
        <div className="space-y-snug">
          {/* THE RUN'S DIAGNOSIS, IN THE SERVER'S WORDS, ABOVE THE DOCUMENT.
              A completed run that missed the page-density floor used to look
              exactly like one that cleared it: the measurement was in the
              result and nothing on this page read it, so a 24%-full last page
              arrived as a quiet success. This is where the reader is told.
              Each string gets its own banner so two distinct problems never
              collapse into one paragraph. Additive to the canvas's own amber
              captions, which measure the draft on screen — these describe the
              document the run actually shipped. */}
          {warnings.length > 0 && (
            <div className="space-y-snug">
              {warnings.map((warning, index) => (
                <Slip key={index} tone="flag">
                  {warning}
                </Slip>
              ))}
            </div>
          )}

          {/* THE TWO RUNS THE DOCUMENT EDITOR CANNOT SERVE.
              Both used to fall through to the LaTeX tab. With that gone they
              are terminal, so each has to end on the action that resolves it
              rather than on an explanation and a dead end. */}
          {!hasBuilder && (
            <Slip tone="pen">
              This resume was tailored before the editor existed, so there are no structured
              fields to edit, only the finished document. Download it below, or tailor again to
              get an editable one.
            </Slip>
          )}

          {locked && (
            <Slip tone="flag">
              This resume was hand-edited in LaTeX, so its structured fields no longer describe
              it and editing them would overwrite that work. Download it below, or tailor again
              to start a fresh, editable resume.
            </Slip>
          )}

          {hasBuilder && !locked ? (
            <div className="space-y-snug">
              {/* ONE PANE UNTIL THERE IS ROOM FOR TWO. The split does not
                  survive 390px, and it does not survive 1024 either — shrinking
                  it gives two unusable columns rather than one usable one. */}
              <div className="flex border border-rule bg-field-2 xl:hidden" data-tour="tailor-panes">
                {(["edit", "preview"] as const).map((pane) => (
                  <button
                    key={pane}
                    type="button"
                    onClick={() => setMobilePane(pane)}
                    className={`hit-target flex-1 px-3 py-1.5 text-meta font-medium ${
                      mobilePane === pane ? "bg-field text-ink" : "text-ink-3"
                    }`}
                  >
                    {pane === "edit" ? "Edit" : "Preview PDF"}
                  </button>
                ))}
              </div>

              {/* `minmax(0,1fr)` ON THE BASE COLUMN TOO, not just at `xl:`.
                  A grid track defaults to `auto`, which refuses to shrink below
                  its content — and the content here is a letter page fixed at
                  8.5in. On a 390px phone that made the whole DOCUMENT 816px
                  wide and the app shell 864px, so the entire page scrolled
                  sideways and took the docked bottom nav with it. The panel has
                  always had `overflow-x-auto` to scroll the page inside itself;
                  it could never fire, because nothing upstream would give up
                  the width. */}
              {/* The preview track is a RANGE, not a fixed 24rem. Held fixed,
                  every pixel the window gains goes to the document column and
                  none to the proof beside it at 1280, where the document is
                  already the tighter of the two. */}
              <div className="grid gap-snug grid-cols-[minmax(0,1fr)] xl:grid-cols-[minmax(0,1fr)_minmax(18rem,24rem)]">
                <div className={`min-w-0 ${mobilePane === "edit" ? "" : "hidden xl:block"}`}>
                  <p className="mb-1 text-micro text-ink-3">
                    Click a line to edit it. Drag a handle to reorder, or press − to hide.
                  </p>
                  {/* The margin holds the drag handles, so the page needs room
                      to its left that a phone does not have to spare — hence a
                      narrower gutter below `sm`, where every pixel of width is
                      one the document does not get. */}
                  <div className="pl-5 sm:pl-8">
                    <ResumeCanvas
                      resume={resume}
                      layout={layout}
                      onResumeChange={setResume}
                      onLayoutChange={setLayout}
                      estimatedPages={result?.estimated_pages}
                      pageCount={result?.estimated_page_count}
                      pageCountUncertain={result?.page_count_uncertain}
                      pageBudget={result?.page_budget}
                      overBudget={result?.over_budget}
                      underFilled={result?.under_filled}
                      measuredPages={result?.measured_page_count}
                      lastPageFillRatio={result?.last_page_fill_ratio}
                      densitySatisfied={result?.density_satisfied}
                      onFitToBudget={() => fitToBudget.mutate()}
                      fitting={fitToBudget.isPending}
                      // The server's number describes what the server holds.
                      // While an edit is still in flight it is a page behind,
                      // and saying so is better than showing a stale count as
                      // if it were current.
                      pendingEdit={
                        JSON.stringify(toSavePayload(resume)) !== savedResume.current ||
                        JSON.stringify(layout) !== savedLayout.current
                      }
                    />
                  </div>

                  {/* The only layout controls left. Order and visibility are
                      direct manipulation on the page above; these four are the
                      numbers you cannot express by pointing at something, and
                      they change the document live so their effect on length is
                      visible while you drag. */}
                  <div className="mt-3 border border-rule bg-field-2 p-3">
                    <PageMetrics layout={layout} onChange={setLayout} />
                  </div>

                  {/* NO SAVE BUTTON. Edits save themselves and the PDF beside
                      them rebuilds, so the only thing left to report is which
                      of those is currently happening. A button here would be a
                      button whose job is already done — and leaving one is how
                      the PDF used to end up a different document from the one
                      on screen. Failure still needs a way out, so a retry
                      appears only when there is something to retry. */}
                  <div className="mt-3 flex flex-wrap items-center gap-tight text-meta">
                    {saveResume.error || saveLayout.error ? (
                      <>
                        <span className="text-stamp">
                          {errorText(saveResume.error ?? saveLayout.error, "Could not save.")}
                        </span>
                        <Button
                          size="sm"
                          onClick={() => {
                            if (saveResume.error) saveResume.mutate();
                            if (saveLayout.error) saveLayout.mutate();
                          }}
                        >
                          Retry
                        </Button>
                      </>
                    ) : (
                      <span className="text-ink-3">
                        {saveResume.isPending || saveLayout.isPending
                          ? "Saving…"
                          : pdfStale
                            ? "Updating the PDF…"
                            : "Saved. The PDF is this document."}
                      </span>
                    )}
                  </div>
                </div>

                <div data-tour="tailor-preview" className={`min-w-0 ${mobilePane === "preview" ? "" : "hidden xl:block"}`}>
                  <PreviewPane
                    pdfUrl={pdfUrl}
                    compiling={compiling}
                    stale={pdfStale}
                    logs={logs}
                    onCompile={() => void compile(latex)}
                    onDownload={() => void download(latex)}
                    onDownloadDocx={locked ? undefined : () => void downloadDocx()}
                    copyText={locked ? undefined : tailoredText}
                    onSaveText={saveText}
                    copyJd={jobId ? jdText : undefined}
                    copyJdAndResume={jobId && !locked ? jdAndResumeText : undefined}
                    onSaveJd={saveJdText}
                    copyTex={latex ? () => latex : undefined}
                    onSaveTex={() => saveTex(latex)}
                    onCopyError={setLogs}
                  />
                </div>
              </div>
            </div>
          ) : (
            // No structured fields to edit — the document is what it is. The
            // PDF path is unchanged, so it still compiles and downloads.
            <PreviewPane
              pdfUrl={pdfUrl}
              compiling={compiling}
              logs={logs}
              onCompile={() => void compile(latex)}
              onDownload={() => void download(latex)}
              onDownloadDocx={locked ? undefined : () => void downloadDocx()}
              copyText={locked ? undefined : tailoredText}
              onSaveText={saveText}
              copyJd={jobId ? jdText : undefined}
              copyJdAndResume={jobId && !locked ? jdAndResumeText : undefined}
              onSaveJd={saveJdText}
              copyTex={latex ? () => latex : undefined}
              onSaveTex={() => saveTex(latex)}
              onCopyError={setLogs}
            />
          )}
        </div>
      )}
    </Page>
  );
}















/* THE STEP THIS PAGE COULD NOT TAKE.
   ------------------------------------------------------------------
   A tailored resume exists to be sent, and the moment it is sent is a moment
   the reader spends here: the PDF is downloaded, the employer's form is open
   in the next tab. Recording it, though, happened somewhere else entirely —
   back on Applications, hunting for the row among everything else saved. The
   register is divided by stage now, so the row was not even where they left
   it: tailoring had already moved it to Tailored.

   So the act ends where it starts. This is the register's own `/select` call,
   made from the page where applying actually happens, and it finishes on the
   register at the Applied section. A plain redirect landed at the top and made
   the row that had just moved farther down the register appear to disappear.

   IT LIVES IN THE PAGE HEAD. The preview is a hidden tab on narrow screens,
   so putting this run-level action beside Download PDF made it disappear from
   the default Edit view. The head is shared by both panes and remains the one
   stable place whether the run came from a direct link or the local picker. */
function MarkApplied({ jobId, status }: { jobId: string; status: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();

  const mark = useMutation({
    mutationFn: () =>
      api<{ applications?: unknown[] }>(`/api/workspace/jobs/${jobId}/select`, {
        method: "POST",
        // FALSE, for the reason the register's own stage control gives: `true`
        // is what clears `tailored_run_id` on a move back to interested, and
        // this is the opposite move. Sending it would orphan the very resume
        // the reader is looking at.
        body: { status: "applied", manual_status_change: false },
      }),
    onSuccess: (data) => {
      // The endpoint answers with the whole refreshed register. Seed it before
      // navigation so the Applied section and its anchor exist on first paint.
      if (data?.applications) queryClient.setQueryData(["applications"], data);
      void queryClient.invalidateQueries({ queryKey: ["jobs"] });
      router.push("/applications#stage-applied" as Route);
    },
  });

  // NO JOB BEHIND THIS RUN. A resume tailored against a pasted JD whose entry
  // has since been deleted has nothing to move, and a button that cannot act
  // is worse than no button at all.
  if (!jobId) return null;

  if (SENT_STAGES[status]) {
    // Already out with an employer. A stamp rather than a disabled button:
    // there is no action left here, only a fact, and the register is where a
    // stage moves once it has one.
    return (
      <Mark tone="pen" title="Change the stage on the Applications page.">
        {SENT_STAGES[status]}
      </Mark>
    );
  }

  return (
    <span className="inline-flex flex-col items-start gap-0.5">
      <Button onClick={() => mark.mutate()} loading={mark.isPending}>
        Mark as applied
      </Button>
      {mark.error && (
        <span className="text-meta text-stamp">
          {errorText(mark.error, "Could not record that.")}
        </span>
      )}
    </span>
  );
}


function PreviewPane({
  pdfUrl,
  compiling,
  stale = false,
  logs,
  onCompile,
  onDownload,
  onDownloadDocx,
  copyText,
  onSaveText,
  copyJd,
  copyJdAndResume,
  onSaveJd,
  copyTex,
  onSaveTex,
  onCopyError,
  onCopied,
}: {
  pdfUrl: string;
  compiling: boolean;
  stale?: boolean;
  logs: string;
  onCompile: () => void;
  onDownload: () => void;

  onDownloadDocx?: () => void;

  //: Absent for a hand-edited run, which has no structured document for the
  //: server to flatten — the same reason Word is absent for one.
  copyText?: () => Promise<string>;
  onSaveText: (text: string) => void;

  //: Absent when the run is not linked to a saved job; the pair is absent for
  //: a hand-edited run for the same reason `copyText` is.
  copyJd?: () => Promise<string>;
  copyJdAndResume?: () => Promise<string>;
  onSaveJd: (what: "jd" | "jd-resume") => (text: string) => void;

  copyTex?: () => string;
  onSaveTex: () => void;

  onCopyError: (message: string) => void;
  onCopied?: (format: string, route: "clipboard" | "fallback") => void;
}) {
  return (
    <div className="flex flex-col xl:sticky xl:top-[calc(var(--spacing-topbar)+1rem)] xl:h-fit">
      <div className="relative border border-rule bg-field-2">
        {pdfUrl ? (
          /* `<object>`, NOT `<iframe>`. Mobile browsers — iOS Safari most of
             all — refuse to render a PDF inside an iframe: no plugin, no
             viewer, and a blob: URL gets no special treatment. The frame came
             up blank and the pane looked broken with nothing saying why.
             `<object>` falls back to its CHILDREN when the browser cannot
             display the type, so the phone gets a real way to open the file
             instead of an empty box. Desktop is unchanged — it renders the
             object inline exactly as it rendered the iframe. */
          <object
            data={pdfUrl}
            type="application/pdf"
            title="Resume preview"
            className="block h-[60vh] w-full"
          >
            <div className="grid h-[60vh] place-items-center gap-3 px-6 text-center">
              <p className="text-meta text-ink-2">
                This browser will not display a PDF inline. The document is built and ready:
                open it in your PDF viewer, or use Download below.
              </p>
              <a
                href={pdfUrl}
                target="_blank"
                rel="noreferrer"
                className="hit-target border border-pen-border bg-pen-soft px-3 py-2 text-meta font-medium text-pen-strong"
              >
                Open the PDF
              </a>
              <p className="text-micro text-ink-4">
                The Edit tab shows the same document to scale, with the same line and page breaks.
              </p>
            </div>
          </object>
        ) : (
          <div className="grid h-[60vh] place-items-center px-6 text-center">
            <CompilerWarmup compiling={compiling} />
          </div>
        )}

        {/* Dimmed rather than replaced. Removing the old page to say "this is
            out of date" leaves nothing to look at for the seconds it takes to
            rebuild, which is worse than a page that is one edit behind and
            says so. */}
        {pdfUrl && (compiling || stale) && (
          <div className="pointer-events-none absolute inset-0 flex items-start justify-center bg-field/60 pt-4">
            <span className="border border-rule bg-field px-2 py-1 text-meta text-ink-2">
              {compiling ? "Rebuilding…" : "One edit behind"}
            </span>
          </div>
        )}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-tight">
        <Button variant="primary" onClick={onDownload} disabled={compiling || !pdfUrl}>
          Download PDF
        </Button>
        {copyText && (
          /* BESIDE THE DOWNLOAD, AND NEARLY ITS EQUAL, because it is the other
             half of how a resume is actually submitted. The employer either
             takes a file or asks for the text in a box, and this page only
             ever answered the first. Drag-selecting the PDF — the workaround
             it replaces — picks up page furniture, drops the bullet marks and
             on some viewers scrambles the header line. */
          <CopyButton
            getText={copyText}
            label="Copy text"
            copiedLabel="Copied"
            savedLabel="Saved as .txt"
            onFallback={onSaveText}
            onDone={(route) => onCopied?.("txt", route)}
            onError={onCopyError}
            title="The resume as plain text, for an application form that asks you to paste it."
          />
        )}
        {onDownloadDocx && (
          /* SECONDARY, AND IT SAYS WHY IT EXISTS. The PDF is the document this
             product typesets and measures; Word is the file some recruiters
             ask to edit. Presenting them as equal choices would imply the page
             gauge applies to both, and it does not. */
          <Button size="sm" onClick={onDownloadDocx} title="For a recruiter who asks to edit it. Word decides its own page breaks.">
            Word (.docx)
          </Button>
        )}
        {copyJd && (
          /* THE JOB, FOR WHATEVER READS TEXT NEXT - a chat window, a message
             to a referrer, a notes file. Small, like Word: the resume is what
             this page is for, and the posting is a click away on its own
             site; this is the shortcut for the person who wants both in one
             place without opening either. */
          <CopyButton
            size="sm"
            getText={copyJd}
            label="Copy JD"
            copiedLabel="Copied"
            savedLabel="Saved as .txt"
            onFallback={onSaveJd("jd")}
            onDone={(route) => onCopied?.("jd", route)}
            onError={onCopyError}
            title="The job description this resume was written for, as plain text."
          />
        )}
        {copyJdAndResume && (
          <CopyButton
            size="sm"
            getText={copyJdAndResume}
            label="Copy JD + resume"
            copiedLabel="Copied"
            savedLabel="Saved as .txt"
            onFallback={onSaveJd("jd-resume")}
            onDone={(route) => onCopied?.("jd+txt", route)}
            onError={onCopyError}
            title="The job description and this resume as one plain-text block, for a chat or an email."
          />
        )}
        {copyTex && (
          /* LAST, AND SMALLEST, BECAUSE ALMOST NOBODY WANTS IT. The two files
             above are what an employer receives. This one is for the reader who
             types their own resume — it is the document, not a picture of it,
             and it opens the page geometry and every measurement this product
             made to anyone who wants to keep working on it elsewhere.

             A COPY RATHER THAN A DOWNLOAD, because of where it goes: nobody
             opens a .tex to read it, they paste it into an Overleaf project,
             and a file in ~/Downloads is three steps away from that. The
             download is still what happens if the clipboard refuses. */
          <CopyButton
            size="sm"
            getText={copyTex}
            label="Copy LaTeX"
            copiedLabel="Copied"
            savedLabel="Saved as .tex"
            onFallback={onSaveTex}
            onDone={(route) => onCopied?.("tex", route)}
            onError={onCopyError}
            title="The LaTeX source this resume is typeset from. Compiles as-is on Overleaf or any TeX install."
          />
        )}
        {/* Only when the automatic path has failed. A compile button beside a
            pane that compiles itself is furniture until something breaks. */}
        {Boolean(logs) && (
          <Button onClick={onCompile} loading={compiling}>
            Try again
          </Button>
        )}
      </div>
      {logs && (
        <pre
          role="alert"
          className="mt-2 max-h-40 overflow-auto border border-stamp-border bg-stamp-soft p-2 measured text-meta whitespace-pre-wrap text-stamp"
        >
          {logs}
        </pre>
      )}
    </div>
  );
}

















function CompilerWarmup({ compiling }: { compiling: boolean }) {
  return (
    <p className="text-meta text-ink-3">
      {compiling ? "Building the PDF." : "The PDF appears here as soon as it is built."}
    </p>
  );
}
