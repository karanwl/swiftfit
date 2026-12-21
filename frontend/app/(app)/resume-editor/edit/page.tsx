"use client";

import { BaseResumeEditor } from "@/components/settings/base-resume";

/** The base resume, edited field by field. Every change autosaves to the
 *  resume each tailored version is built from. */
export default function ResumeEditorPage() {
  return (
    <div className="space-y-snug">
      <header className="max-w-prose space-y-1">
        <h1 className="font-display text-title text-ink">Edit your resume</h1>
        <p className="text-meta text-ink-3">
          Every change autosaves to the resume your tailored versions are built from.
        </p>
      </header>
      <BaseResumeEditor pdf />
    </div>
  );
}
