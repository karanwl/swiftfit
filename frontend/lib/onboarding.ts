"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { BASE_RESUME_KEY } from "./base-resume";

/* ONBOARDING IS THREE STEPS: where the AI runs (reading the resume is itself
   a model call, so this comes first), the resume every tailored resume is
   written from, and how long those resumes should be. The wizard ends on the
   Applications register, where jobs are added. */

export type StepId = "ai" | "resume" | "resume_shape";

export interface OnboardingStep {
  id: StepId;
  complete: boolean;
}

export interface OnboardingStatus {
  steps: OnboardingStep[];
  complete: boolean;
  next_step: StepId | "";
  completed_count: number;
  total_steps: number;
  email_verified: boolean;
}

export const STEP_COPY: Record<StepId, { nav: string; title: string; why: string }> = {
  ai: {
    nav: "AI",
    title: "Choose who does the AI work",
    why: "Connect the AI agent you already use, with no key needed, or give SwiftFit your own key or a local model.",
  },
  resume: {
    nav: "Resume",
    title: "Start with your resume",
    why: "Every tailored resume is written from it, so it is the one thing the app cannot do without.",
  },
  resume_shape: {
    // "Format", NOT "Resume shape". The rail already has a step called
    // "Resume", and two adjacent entries both starting with that word is a
    // sidebar you have to read twice.
    nav: "Format",
    title: "How long should your resume be?",
    why: "Every resume is tailored to one job. This decides how much page it gets, and what goes on it, or hands that decision to the app.",
  },
};

export const STEP_ORDER: StepId[] = ["ai", "resume", "resume_shape"];

/** The next unfinished step after `from`, or null when setup is done. */
export function nextStepAfter(from: StepId, complete: Iterable<StepId>): StepId | null {
  const done = new Set(complete);
  const later = STEP_ORDER.slice(STEP_ORDER.indexOf(from) + 1);
  return later.find((id) => !done.has(id)) ?? null;
}

export function useOnboardingStatus(enabled = true) {
  return useQuery({
    queryKey: ["onboarding"],
    queryFn: () => api<OnboardingStatus>("/api/workspace/onboarding"),
    enabled,
    staleTime: 30_000,
  });
}

/* ONLY A FIRST RUN IS WALKED INTO THE WIZARD.

   Sending every install with unfinished setup to `/welcome` would turn setup
   into a gate met on every launch. An install with no resume is the one that
   is really new: there is nothing in the app for it to land on. Keyed on the
   resume rather than on `completed_count`, because a key supplied through the
   environment completes the AI step before anyone has seen the app. This is
   about the ROOT ROUTE only: `/welcome` itself still opens for anyone. */
export function isFirstRun(status: OnboardingStatus | undefined): boolean {
  if (!status || status.complete) return false;
  return !status.steps.find((step) => step.id === "resume")?.complete;
}

function useAdoptStatus() {
  const queryClient = useQueryClient();
  return (data: { onboarding?: OnboardingStatus }) => {
    if (data.onboarding) queryClient.setQueryData(["onboarding"], data.onboarding);
    void queryClient.invalidateQueries({ queryKey: ["profile"] });
  };
}

export interface ResumeParseResult {
  onboarding?: OnboardingStatus;
}

export function useParseResume() {
  const adopt = useAdoptStatus();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: File | string) => {
      let text: string;
      if (typeof input === "string") {
        text = input.trim();
      } else {
        const form = new FormData();
        form.append("file", input);
        const extracted = await api<{ text?: string }>("/api/workspace/resume-file", {
          method: "POST",
          body: form,
        });
        text = String(extracted.text ?? "").trim();
      }
      if (text.length < 80) {
        throw new Error(
          "There isn't enough readable text in that. If it's a scanned PDF, paste the text instead.",
        );
      }
      return api<ResumeParseResult>("/api/workspace/onboarding/resume", {
        method: "POST",
        body: { resume_text: text },
      });
    },
    onSuccess: (data) => {
      adopt(data);
      // THE DOCUMENT CHANGED, NOT JUST THE PROFILE. `store_parsed_resume`
      // clears the structured document on the way through, so every cached view
      // of the base resume is now a picture of a resume this account no longer
      // has. Settings reads it as the resume card and `/resume-editor/edit`
      // reads it as the document.
      void queryClient.invalidateQueries({ queryKey: BASE_RESUME_KEY });
      void queryClient.invalidateQueries({ queryKey: ["resume-shape"] });
    },
  });
}

export function resolveStep(status: OnboardingStatus | undefined, requested: string | null): StepId {
  if (requested && (STEP_ORDER as string[]).includes(requested)) return requested as StepId;
  const next = status?.next_step;
  if (next && (STEP_ORDER as string[]).includes(next)) return next as StepId;
  return "ai";
}
