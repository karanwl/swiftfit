"use client";

import { api } from "./api";
import type { Ref } from "./resume-plan";
import type { LayoutState } from "@/components/tailor/layout-panel";
import type { ResumeDraft } from "./resume-draft";
























// EVERY KIND OF MARK THE CHECK CAN DRAW, most severe first — the order
// `_finding_for` ranks them in when a bullet earns more than one. Named as a
// value rather than left inline in the union so the panel can be forced to
// account for all of them; see `CheckSummary`.
export const FINDING_KINDS = ["interchangeable", "no_proof", "filler"] as const;

export type FindingKind = (typeof FINDING_KINDS)[number];

export interface Finding {

  ref: Ref;
  kind: FindingKind;

  label: string;

  detail: string;
}

// A COUNT PER MARKER KIND, summing to the number of marks on the page.
//
// These used to be counts of the VERDICTS, which is not the same thing: a
// bullet earns one mark, the most severe of the kinds it fits, so the panel
// named categories it had marked none of ("2 end in a purpose rather than a
// result", with no such mark anywhere) and drew marks it named nowhere. See
// `review` in the backend's quality.py.
//
// WRITTEN AS AN INTERSECTION WITH `Record<FindingKind, number>` so that is
// structural rather than a convention: adding a kind to `FINDING_KINDS` fails
// the build here and at `COUNT_LABELS` until both the number and the sentence
// describing it exist.
export type CheckSummary = { bullets: number; proof: number } & Record<FindingKind, number>;

export interface ResumeCheck {
  summary: CheckSummary;
  findings: Finding[];
}



export function findingKey(ref: Ref): string {
  return ref.join(".");
}

export function findingsByRef(findings: Finding[]): Record<string, Finding> {
  const out: Record<string, Finding> = {};
  for (const finding of findings) out[findingKey(finding.ref)] = finding;
  return out;
}









export function checkHeadline(summary: CheckSummary): string {
  if (!summary.bullets) return "No bullets to read yet.";
  return `${summary.proof} of ${summary.bullets} bullets carry evidence`;
}

export async function fetchResumeCheck(
  resume: ResumeDraft,
  layout: LayoutState,
): Promise<ResumeCheck> {
  return api<ResumeCheck>("/api/tools/resume/check", {
    method: "POST",
    body: { resume, layout },
  });
}
