"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, apiBlob } from "./api";
import type { LayoutState } from "@/components/tailor/layout-panel";
import type { OnboardingStatus } from "./onboarding";
import { contactDetails, normalizeDraft, type ResumeDraft } from "./resume-draft";


















const DRAFT_KEY = "swiftfit_tool_resume_draft";









const LEGACY_DRAFT_KEY = "nexa_tool_resume_draft";




const MIN_PARSEABLE_CHARS = 200;



export const TOOL_DEFAULT_LAYOUT: LayoutState = {
  section_order: [],
  hidden_sections: [],
  margin_vertical_in: 0.5,
  margin_horizontal_in: 0.5,
  font_size_pt: 10,
  line_spacing: 1,
};

interface ClaimResult {
  onboarding?: OnboardingStatus;
}

export interface ToolDraft {
  resume: ResumeDraft;
  layout: LayoutState;


  savedAt: number;
}












export function draftScale(resume: ResumeDraft): string {
  const roles = resume.experience?.length ?? 0;
  const bullets =
    (resume.experience ?? []).reduce((n, role) => n + (role.bullets?.length ?? 0), 0) +
    (resume.education ?? []).reduce((n, entry) => n + (entry.bullets?.length ?? 0), 0);
  const parts: string[] = [];
  if (roles) parts.push(roles === 1 ? "one role" : `${roles} roles`);
  if (bullets) parts.push(bullets === 1 ? "one bullet" : `${bullets} bullets`);
  if (resume.summary?.trim()) parts.push("a summary");
  if (!parts.length) return "";
  if (parts.length === 1) return parts[0]!;
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}









export function loadDraft(): ToolDraft | null {
  if (typeof window === "undefined") return null;
  try {
    const raw =
      window.localStorage.getItem(DRAFT_KEY) ?? window.localStorage.getItem(LEGACY_DRAFT_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<ToolDraft>;
    if (!parsed?.resume) return null;
    return {
      // NORMALISED, NOT CAST. See `normalizeDraft` — this is the boundary where
      // arbitrary stored bytes become a document the canvas will iterate.
      resume: normalizeDraft(parsed.resume as Partial<ResumeDraft>),
      layout: { ...TOOL_DEFAULT_LAYOUT, ...(parsed.layout ?? {}) },
      savedAt: typeof parsed.savedAt === "number" ? parsed.savedAt : 0,
    };
  } catch {
    return null;
  }
}

export function saveDraft(resume: ResumeDraft, layout: LayoutState): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      DRAFT_KEY,
      JSON.stringify({ resume, layout, savedAt: Date.now() } satisfies ToolDraft),
    );
    // Migrated: the draft now lives under the new name, so leaving the old
    // copy would let a stale version reappear if the new one were ever cleared.
    window.localStorage.removeItem(LEGACY_DRAFT_KEY);
  } catch {
    // Quota, a private window, storage switched off. The editor keeps working
    // on the copy in memory; only the reload survives less well.
  }
}

export function clearDraft(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(DRAFT_KEY);
    // Both, or "start over" leaves the pre-rename draft behind to be picked
    // up again on the next visit as if nothing had been cleared.
    window.localStorage.removeItem(LEGACY_DRAFT_KEY);
  } catch {
    // Nothing to do, and nothing worth telling the user about.
  }
}




















export async function parseResumeInput(input: File | string): Promise<ResumeDraft> {
  let text = typeof input === "string" ? input : "";
  if (input instanceof File) {
    const form = new FormData();
    form.append("file", input);
    const extracted = await api<{ text?: string }>("/api/tools/resume/extract", {
      method: "POST",
      body: form,
    });
    text = extracted.text ?? "";
  }
  if (text.trim().length < MIN_PARSEABLE_CHARS) {
    throw new Error(
      "There wasn't enough readable text in that. It may be a scanned image. Paste the text instead.",
    );
  }
  const result = await api<{ resume: ResumeDraft }>("/api/tools/resume/parse", {
    method: "POST",
    body: { resume_text: text },
  });
  return { ...result.resume, contact: contactDetails(result.resume.contact) };
}







export async function fetchToolPdf(resume: ResumeDraft, layout: LayoutState): Promise<Blob> {
  return apiBlob("/api/tools/resume/pdf", {
    method: "POST",
    body: { resume, layout },
  });
}















export type ToolFormat = "pdf" | "docx" | "txt";

export function fetchToolFile(
  format: ToolFormat,
  resume: ResumeDraft,
  layout: LayoutState,
): Promise<Blob> {
  return apiBlob(`/api/tools/resume/${format}`, {
    method: "POST",
    body: { resume, layout },
  });
}













export function useClaimDraft() {
  const queryClient = useQueryClient();
  return useMutation<ClaimResult, Error, ToolDraft>({
    mutationFn: (draft) =>
      api<ClaimResult>("/api/workspace/resume/claim", {
        method: "POST",
        body: { resume: draft.resume, layout: draft.layout },
      }),
    onSuccess: (data) => {
      // THE DRAFT IS DROPPED ONLY ON SUCCESS. It now lives in an account, so a
      // second copy in this browser is a stale document waiting to be offered
      // again — but clearing it before the request returned would lose the
      // work outright if the request failed.
      clearDraft();
      if (data.onboarding) queryClient.setQueryData(["onboarding"], data.onboarding);
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
      void queryClient.invalidateQueries({ queryKey: ["base-resume"] });
    },
  });
}
