"use client";

import { useState } from "react";
import Link from "next/link";
import { Skeleton, errorText } from "@/components/ui/layout";
import { Button, Mark, Slip, buttonClass } from "@/components/ui/primitives";
import { ResumeIntake } from "@/components/ui/resume-intake";
import { useBaseResume, useUploadBaseResume } from "@/lib/base-resume";
import { draftScale } from "@/lib/public-resume";






















export function ResumeCard() {
  const query = useBaseResume();
  const upload = useUploadBaseResume();
  const [replacing, setReplacing] = useState(false);

  if (query.isPending) {
    return (
      <div className="space-y-2 border border-rule bg-field p-4">
        <Skeleton className="h-4 w-1/3" />
        <Skeleton className="h-3 w-2/3" />
      </div>
    );
  }

  if (query.error) {
    return <Slip>{errorText(query.error, "Could not load your resume.")}</Slip>;
  }

  const resume = query.data?.resume ?? null;
  const scale = resume ? draftScale(resume) : "";

  // NO RESUME: the drop zone IS the card. Nothing to state, and a card saying
  // "none" above a button that opens a file picker is two steps where the
  // upload itself is one.
  if (!resume) {
    return (
      <ResumeIntake
        onSubmit={(input) => upload.mutate(input)}
        pending={upload.isPending}
        error={upload.error}
        submitLabel="Choose a file"
        pendingNote={
          <>Reading it now. It writes your profile and the roles you are matched against.</>
        }
      />
    );
  }

  return (
    <div className="space-y-snug">
      <div className="flex flex-wrap items-center justify-between gap-3 border border-rule bg-field p-4">
        <div className="min-w-0">
          <p className="caption">Stored resume</p>
          <p className="mt-0.5 truncate font-display text-section text-ink">
            {resume.name || "Untitled resume"}
          </p>
          {/* COUNTED, NOT DESCRIBED. "Your resume is saved" is a sentence about
              a mechanism; "3 roles and 14 bullets" is a sentence about what is
              actually in the file, and it is the one that tells somebody
              whether the upload they just did landed. */}
          {scale && <p className="measured mt-0.5 text-meta text-ink-2">{scale}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-tight">
          <Link href="/resume-editor/edit" className={buttonClass("primary", "sm")}>
            Open editor
          </Link>
          <Button size="sm" variant="ghost" onClick={() => setReplacing((open) => !open)}>
            {replacing ? "Keep this one" : "Replace"}
          </Button>
        </div>
      </div>

      {query.data?.needs_import && !replacing && (
        <p className="max-w-prose text-meta text-ink-3">
          This resume was read for job matching, so the editor may be missing your summary
          and contact line. Opening it offers to recover them.
        </p>
      )}

      {/* REPLACING IS ASKED FOR, NOT OFFERED. A drop zone sitting permanently
          under a stored resume is an invitation to overwrite it, and the
          overwrite is total: a parse replaces every entry, every skill and the
          document the editor holds. Behind a press, with the consequence
          stated, it is a decision instead of an accident. */}
      {replacing && (
        <div className="space-y-snug border border-rule-strong bg-field-2 p-4">
          <p className="max-w-prose text-meta text-ink-2">
            <Mark tone="stamp">Replaces everything</Mark>{" "}
            <span className="align-middle">
              The new file becomes your resume outright — every role, every skill and any
              edits you have made in the editor. Tailored resumes already written keep the
              text they were written with.
            </span>
          </p>
          <ResumeIntake
            onSubmit={(input) => upload.mutate(input, { onSuccess: () => setReplacing(false) })}
            pending={upload.isPending}
            error={upload.error}
            submitLabel="Choose a file"
            pendingNote={<>Reading it now. This replaces the resume above when it finishes.</>}
          />
        </div>
      )}
    </div>
  );
}
