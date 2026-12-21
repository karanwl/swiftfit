"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { BASE_RESUME_KEY, type BaseResumeState } from "./base-resume";

/* THE EVIDENCE INTERVIEW.

   Every tailoring pass can only reorder and reword the facts the base resume
   states — measured on a real run, 22 bullets and five facts, and the writer,
   polisher and filler all fought over the same five. The one thing that can
   add a sixth is the person, who knows "about 40 deliveries a day" without
   looking anything up. So the server picks the weakest bullets, writes one
   question each, and rewrites only the ones that get an answer — with a hard
   rule that no number may appear that the person or the bullet did not state. */

export type EvidenceRef = (string | number)[];

export interface EvidenceQuestion {
  id: string;
  ref: EvidenceRef;
  bullet: string;
  kind: "interchangeable" | "no_proof" | "filler";
  label: string;
  /** The role or project the bullet sits under, for the question's heading. */
  where: string;
  question: string;
}

export interface EvidenceQuestions {
  bullets: number;
  proof: number;
  questions: EvidenceQuestion[];
}

export interface EvidenceAnswer {
  ref: EvidenceRef;
  question: string;
  answer: string;
}

export interface EvidenceApplied {
  ref: EvidenceRef;
  before: string;
  after: string;
  proof: boolean;
}

export type EvidenceResult = BaseResumeState & {
  applied: EvidenceApplied[];
  before: { bullets: number; proof: number };
  after: { bullets: number; proof: number };
};

export type EvidenceSurface = "welcome" | "settings";

export function useEvidenceQuestions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      api<EvidenceQuestions>("/api/workspace/resume/evidence/questions", { method: "POST" }),
    // Asking may have imported the document first (see the route), which
    // changes what the editor should show; the cheapest correct thing is to
    // let it refetch.
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: BASE_RESUME_KEY }),
  });
}

export function useApplyEvidence(surface: EvidenceSurface) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (answers: EvidenceAnswer[]) =>
      api<EvidenceResult>("/api/workspace/resume/evidence/answers", {
        method: "POST",
        body: { answers, surface },
      }),
    onSuccess: (data) => {
      const { applied: _applied, before: _before, after: _after, ...state } = data;
      queryClient.setQueryData(BASE_RESUME_KEY, state);
      // The resume feeds matching and the page-shape diagram, and both cache
      // their own view of it — same set `useSaveBaseResume` invalidates.
      void queryClient.invalidateQueries({ queryKey: ["resume-shape"] });
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
    },
  });
}

/** "3 lines strengthened — 8 of 16 bullets now carry evidence, up from 5." */
export function evidenceHeadline(result: Pick<EvidenceResult, "applied" | "before" | "after">): string {
  const n = result.applied.length;
  if (n === 0) return "Nothing changed — the answers didn't give a fact the lines could carry.";
  const lines = n === 1 ? "1 line strengthened" : `${n} lines strengthened`;
  const gained = result.after.proof - result.before.proof;
  const now = `${result.after.proof} of ${result.after.bullets} bullets now carry evidence`;
  return gained > 0 ? `${lines} — ${now}, up from ${result.before.proof}.` : `${lines} — ${now}.`;
}
