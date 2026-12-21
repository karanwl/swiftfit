"use client";

import { useEffect, useState } from "react";
import { ResumeIntake } from "@/components/ui/resume-intake";
import { Button, Slip } from "@/components/ui/primitives";
import { errorText } from "@/components/ui/layout";
import { useParseResume, type ResumeParseResult } from "@/lib/onboarding";
import { loadDraft, useClaimDraft, type ToolDraft } from "@/lib/public-resume";
import { EvidenceInterview } from "@/components/tailor/evidence-interview";

























/** How the resume step was left. Reported to the parent rather than inferred,
 *  because the parent is where the step event is emitted and these three exits
 *  are the whole reason to instrument this step: an upload and a skip both look
 *  like "reached ideal_role" from the next event alone. */
export type ResumeExit = "upload" | "draft" | "skip";

interface Props {
  onParsed: (result: ResumeParseResult, exit: ResumeExit) => void;
  onSkip: () => void;


  alreadyDone: boolean;
}

export function ResumeStep({ onParsed, onSkip, alreadyDone }: Props) {
  const parse = useParseResume();
  const claim = useClaimDraft();
  const [draft, setDraft] = useState<ToolDraft | null>(null);
  const [dismissed, setDismissed] = useState(false);
  // THE INTERVIEW SITS BETWEEN THE PARSE AND THE STEP'S EXIT. The parse result
  // is held here rather than handed up at once, because the step's exit is
  // where the wizard advances, and this is the one moment the person has the
  // resume in mind and has not yet been asked for anything else. Skipping
  // hands the same result up untouched.
  const [pending, setPending] = useState<{ result: ResumeParseResult; exit: ResumeExit } | null>(
    null,
  );

  // Read once on mount, never during render: `localStorage` does not exist on
  // the server, and a value that differs between the two renders is a
  // hydration mismatch rather than a feature.
  useEffect(() => {
    setDraft(loadDraft());
  }, []);

  const offerDraft = draft !== null && !dismissed && !alreadyDone;

  if (pending) {
    return (
      <div className="space-y-snug">
        <div>
          <h3 className="font-display text-section text-ink">Now make it stronger</h3>
          <p className="mt-1 max-w-prose text-meta text-ink-2">
            A tailored resume can only use the facts your resume states. A minute here adds
            the ones only you know.
          </p>
        </div>
        <EvidenceInterview
          surface="welcome"
          skipLabel="Skip for now"
          onDone={() => onParsed(pending.result, pending.exit)}
        />
      </div>
    );
  }

  return (
    <div className="space-y-snug">
      {offerDraft && (
        <ClaimOffer
          draft={draft}
          pending={claim.isPending}
          error={claim.error}
          onClaim={() =>
            claim.mutate(draft, {
              // No `suggested_target_titles` and no `prefill`: those come from
              // the product parse, and running it here would set
              // `structured = None` and delete the very document being
              // claimed. The titles step starts empty, which it handles.
              onSuccess: (data) =>
                setPending({ result: { onboarding: data.onboarding }, exit: "draft" }),
              // A 409 means this account already has a resume — the draft is
              // from an earlier visit and is not what they want now. Fold the
              // offer away and let the normal upload stand.
              onError: () => setDismissed(true),
            })
          }
          onDismiss={() => setDismissed(true)}
        />
      )}

      <ResumeIntake
        onSubmit={(input) =>
          parse.mutate(input, {
            onSuccess: (result) => setPending({ result, exit: "upload" }),
          })
        }
        pending={parse.isPending}
        error={parse.error}
        pendingNote={
          <>
            Reading it now. This is the one step that takes a moment. It writes your
            profile and suggests the roles to search for.
          </>
        }
        footer={
          <p className="text-meta text-ink-3">
            {alreadyDone
              ? "You already have a resume saved. Uploading here replaces it."
              : "No resume handy? "}
            {!alreadyDone && (
              <button
                type="button"
                onClick={onSkip}
                className="hit-target hit-auto underline underline-offset-2 hover:text-ink"
              >
                Set the rest up by hand
              </button>
            )}
          </p>
        }
      />
    </div>
  );
}











function ClaimOffer({
  draft,
  pending,
  error,
  onClaim,
  onDismiss,
}: {
  draft: ToolDraft;
  pending: boolean;
  error: unknown;
  onClaim: () => void;
  onDismiss: () => void;
}) {
  const name = draft.resume.name?.trim();
  const when = draft.savedAt
    ? new Date(draft.savedAt).toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
      })
    : "";

  return (
    <div className="border border-pen-border bg-pen-soft p-4">
      <h3 className="font-display text-section text-ink">
        Use the resume you built in the editor?
      </h3>
      <p className="mt-1 text-meta text-ink-2">
        {name ? `${name}'s resume` : "A resume"}
        {when ? `, last edited ${when}` : ""} is saved in this browser. Bringing it in
        skips the upload, and moves it somewhere it cannot be lost.
      </p>
      <div className="mt-3 flex flex-wrap gap-tight">
        <Button variant="primary" onClick={onClaim} loading={pending}>
          Use it
        </Button>
        <Button variant="ghost" onClick={onDismiss} disabled={pending}>
          Upload a different one
        </Button>
      </div>
      {error != null && <Slip>{errorText(error, "Could not bring that resume in.")}</Slip>}
    </div>
  );
}
