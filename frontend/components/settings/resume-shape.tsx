"use client";

import { useEffect, useState } from "react";
import { Section, SkeletonList } from "@/components/ui/layout";
import { Slip } from "@/components/ui/primitives";
import { ResumeShapeStep } from "@/components/onboarding/resume-shape-step";
import { useResumeShape, type ResumeShape } from "@/lib/resume-shape";










export function ResumeShapeSettings() {
  const query = useResumeShape();
  const [draft, setDraft] = useState<ResumeShape | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    if (query.data?.shape) setDraft(query.data.shape);
  }, [query.data?.shape]);

  return (
    <Section
      title="Resume shape"
      description="Choose the line below your name, resume length, section detail, and page layout for future tailored resumes."
    >
      {!draft || !query.data ? (
        <SkeletonList rows={2} />
      ) : (
        <div className="space-y-snug">
          {saved && <Slip tone="pass">Saved. This applies to the next resume you tailor.</Slip>}
          <ResumeShapeStep
            shape={draft}
            options={query.data.options}
            onChange={(next) => {
              setSaved(false);
              setDraft(next);
            }}
            onSaved={() => setSaved(true)}
            ctaLabel="Save"
            inSettings
          />
        </div>
      )}
    </Section>
  );
}
