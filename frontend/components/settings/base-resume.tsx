"use client";

import { useEffect, useRef, useState } from "react";
import { ResumeCanvas } from "@/components/tailor/resume-canvas";
import { Section, SkeletonList, EmptyState, errorText } from "@/components/ui/layout";
import { Button, Slip } from "@/components/ui/primitives";
import { EvidenceInterview } from "@/components/tailor/evidence-interview";
import {
  fingerprint,
  useBaseResume,
  useImportBaseResume,
  useSaveBaseResume,
  useUndoBaseResume,
  type BaseResumeLayout,
} from "@/lib/base-resume";
import { contactDetails, type ResumeDraft } from "@/lib/resume-draft";
import { downloadBlob } from "@/lib/download";
import { resumeFileName } from "@/lib/resume-filename";
import { fetchToolFile, saveDraft, TOOL_DEFAULT_LAYOUT, type ToolFormat } from "@/lib/public-resume";
import {
  checkHeadline,
  fetchResumeCheck,
  findingsByRef,
  type ResumeCheck,
} from "@/lib/resume-findings";



























const AUTOSAVE_IDLE_MS = 1200;

const EMPTY_LAYOUT: BaseResumeLayout = { section_order: [], hidden_sections: [] };

export function BaseResumeEditor({ pdf = false }: { pdf?: boolean } = {}) {
  const query = useBaseResume();
  const save = useSaveBaseResume();
  const runImport = useImportBaseResume();
  const undo = useUndoBaseResume();

  const [resume, setResume] = useState<ResumeDraft | null>(null);
  const [layout, setLayout] = useState<BaseResumeLayout>(EMPTY_LAYOUT);
  // WHICH format is in flight, not merely whether one is — three buttons
  // sharing a boolean would all show a spinner for whichever one was pressed.
  const [downloading, setDownloading] = useState<ToolFormat | null>(null);
  const [downloadError, setDownloadError] = useState<unknown>(null);
  const [check, setCheck] = useState<ResumeCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkError, setCheckError] = useState<unknown>(null);
  const [interviewing, setInterviewing] = useState(false);

  const saved = useRef<string>("");

  async function download(format: ToolFormat) {
    if (!resume) return;
    setDownloading(format);
    setDownloadError(null);
    try {
      const blob = await fetchToolFile(format, resume, { ...TOOL_DEFAULT_LAYOUT, ...layout });
      downloadBlob(blob, resumeFileName(resume.name ?? "", "", format));
    } catch (error) {
      setDownloadError(error);
    } finally {
      setDownloading(null);
    }
  }

  async function runCheck() {
    if (!resume) return;
    setChecking(true);
    setCheckError(null);
    try {
      setCheck(await fetchResumeCheck(resume, { ...TOOL_DEFAULT_LAYOUT, ...layout }));
    } catch (error) {
      setCheckError(error);
    } finally {
      setChecking(false);
    }
  }

  const server = query.data;

  useEffect(() => {
    if (!server?.resume) return;
    setResume({ ...server.resume, contact: contactDetails(server.resume.contact) });
    setLayout(server.layout);
    saved.current = fingerprint(server.resume, server.layout);
  }, [server?.resume, server?.layout]);

  useEffect(() => {
    if (!resume) return;
    const payload = fingerprint(resume, layout);
    if (payload === saved.current) return;
    const timer = setTimeout(() => {
      // Claim the baseline BEFORE the request, not in `onSuccess`. The response
      // re-enters `resume` through the sync effect above, and if the baseline
      // were still the old one that arrival would look like a fresh edit and
      // save again, forever.
      saved.current = payload;
      save.mutate({ resume, layout });
      // AND INTO THE BROWSER DRAFT. `JobMatchTool` reads its resume from
      // `swiftfit_tool_resume_draft`, and the only thing that ever wrote that
      // key was the anonymous editor this component replaced — so the job
      // match showed its empty state to everyone, signed in or not. Written
      // here rather than on load: the draft should be what the person last
      // edited, not what the server last returned.
      saveDraft(resume, { ...TOOL_DEFAULT_LAYOUT, ...layout });
    }, AUTOSAVE_IDLE_MS);
    return () => clearTimeout(timer);
    // `save` is a new object every render; depending on it would restart the
    // timer continuously and nothing would ever save.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resume, layout]);

  if (query.isPending) return <SkeletonList rows={3} />;

  if (query.error) {
    return (
      <Section title="Your resume">
        <Slip>{errorText(query.error, "Could not load your resume.")}</Slip>
      </Section>
    );
  }

  if (!server?.resume || !resume) {
    return (
      <Section title="Your resume">
        <EmptyState title="No resume yet">
          {/* NAMED, BECAUSE THERE ARE TWO DOORS NOW. This said "upload one
              during setup", which was true when setup was the only place that
              took a file. Settings takes one at any time, and an empty editor
              that does not say where to get a resume from is a dead end. */}
          Add one in Settings — or during setup — and it becomes editable here.
        </EmptyState>
      </Section>
    );
  }

  const unsaved = fingerprint(resume, layout) !== saved.current || save.isPending;

  return (
    <Section
      title="Your resume"
      description="The record every tailored resume is built from. Click any line to edit it, drag to reorder, and add whatever sections your resume actually has."
    >
      <div className="space-y-snug">
        {/* THE IMPORT IS OFFERED, NOT PERFORMED. The stored resume was parsed
            for what matching needs — skills and roles — not for what a document
            needs, so an account that predates this editor has a summary and a
            contact line sitting unread in the uploaded text. Reading them costs
            a model call, which is not something a page load should spend on
            someone's behalf. */}
        {server.needs_import && (
          <div className="border border-rule bg-field p-4">
            <p className="text-meta text-ink">
              This resume was read for job matching, which keeps roles, skills and dates,
              but not your summary, contact line or any section outside the usual six.
              Reading the original upload again recovers them.
            </p>
            <div className="mt-3">
              <Button
                variant="primary"
                size="sm"
                loading={runImport.isPending}
                onClick={() => runImport.mutate()}
              >
                {runImport.isPending ? "Reading your resume…" : "Recover the full resume"}
              </Button>
            </div>
            {runImport.error && (
              <div className="mt-3">
                <Slip>{errorText(runImport.error, "Could not read the resume.")}</Slip>
              </div>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <span className="caption">
            {save.isPending ? "Saving…" : unsaved ? "Unsaved changes" : "Saved"}
          </span>
          {/* ONE SLOT, spent only on a save that REMOVED something — see
              `_removes_content` on the backend. Typing does not consume it, so
              this reaches back to the last deletion rather than to four seconds
              ago. */}
          {server.can_undo && (
            <Button
              size="sm"
              variant="ghost"
              loading={undo.isPending}
              onClick={() => undo.mutate()}
            >
              Undo last deletion
            </Button>
          )}
        </div>

        {save.error && (
          <Slip>
            {errorText(save.error, "Could not save.")}{" "}
            <button
              type="button"
              className="underline underline-offset-2"
              onClick={() => save.mutate({ resume, layout })}
            >
              Try again
            </button>
          </Slip>
        )}

        {/* The same gutter the Tailor page gives the canvas, and deliberately
            the same numbers: two surfaces showing one component at two
            different insets read as two different editors. */}
        <div className="pl-5 sm:pl-8">
          <ResumeCanvas
            resume={resume}
            layout={layout}
            onResumeChange={setResume}
            onLayoutChange={setLayout}
            pendingEdit={unsaved}
            findings={check ? findingsByRef(check.findings) : undefined}
          />
        </div>

        {pdf && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <Button
                variant="primary"
                size="sm"
                loading={downloading === "pdf"}
                onClick={() => void download("pdf")}
              >
                {downloading === "pdf" ? "Rendering" : "Download PDF"}
              </Button>
              {/* WORD AND TEXT WERE ALREADY BUILT. Both routes have existed and
                  worked since the free tier shipped; their only caller was the
                  anonymous editor that stopped being rendered, so two finished
                  formats sat unreachable behind a PDF-only button. */}
              <Button
                size="sm"
                loading={downloading === "docx"}
                onClick={() => void download("docx")}
              >
                {downloading === "docx" ? "Rendering" : "Word (.docx)"}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                loading={downloading === "txt"}
                onClick={() => void download("txt")}
              >
                {downloading === "txt" ? "Rendering" : "Plain text"}
              </Button>
            </div>
            {downloadError != null && (
              <Slip>{errorText(downloadError, "Could not render that file.")}</Slip>
            )}
          </div>
        )}

        {/* THE BULLET CHECK, ON DEMAND. It reads text patterns rather than a
            model, so it costs nothing to offer — but it is a button and not an
            effect, because marking up somebody's page the moment it loads
            reads as a verdict nobody asked for. */}
        <div className="space-y-2 border-t border-rule pt-4">
          <div className="flex flex-wrap items-center gap-3">
            <Button size="sm" loading={checking} onClick={() => void runCheck()}>
              {checking ? "Reading" : check ? "Check again" : "Check the bullets"}
            </Button>
            {check && (
              <span className="text-meta text-ink-2">
                {checkHeadline(check.summary)}
                {check.findings.length > 0 && " — marked on the page above."}
              </span>
            )}
          </div>
          <p className="max-w-prose text-micro text-ink-3">
            No score. It marks bullets that state a duty rather than a result, and ones
            that would fit any resume for the job.
          </p>
          {checkError != null && (
            <Slip>{errorText(checkError, "Could not check the resume.")}</Slip>
          )}
        </div>

        {/* THE EVIDENCE INTERVIEW, ON DEMAND. The bullet check above says which
            lines prove nothing; this is the one thing that can fix them, because
            the missing fact is one only the person has. It spends two model
            calls and rewrites the resume, so it is a button and never an
            effect, and it opens in place of the controls rather than in a
            modal — the answers are about the page right above it. */}
        <div className="space-y-2 border-t border-rule pt-4">
          {interviewing ? (
            <EvidenceInterview
              surface="settings"
              skipLabel="Close"
              onDone={(result) => {
                setInterviewing(false);
                // The marks on the page were computed against lines that may
                // no longer exist.
                if (result && result.applied.length > 0) setCheck(null);
              }}
            />
          ) : (
            <>
              <Button size="sm" variant="primary" onClick={() => setInterviewing(true)}>
                Strengthen the weak lines
              </Button>
              <p className="max-w-prose text-micro text-ink-3">
                A few questions about the lines that state a duty rather than a result — a
                count, a before and after, the tool it ran in. Each one is rewritten with what
                you say and nothing you don&apos;t.
              </p>
            </>
          )}
        </div>

        <p className="max-w-prose text-meta text-ink-3">
          Changes here reach the next resume you tailor and the jobs you are matched to.
          Page length and which sections a TAILORED resume carries are set below.
        </p>
      </div>
    </Section>
  );
}
