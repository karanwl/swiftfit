"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import type { ResumeDraft } from "./resume-draft";


















export interface BaseResumeLayout {
  section_order: string[];
  hidden_sections: string[];
}

export interface BaseResumeState {

  resume: ResumeDraft | null;
  layout: BaseResumeLayout;

  can_undo: boolean;



  needs_import: boolean;
}

export const BASE_RESUME_KEY = ["base-resume"];

export function useBaseResume() {
  return useQuery({
    queryKey: BASE_RESUME_KEY,
    queryFn: () => api<BaseResumeState>("/api/workspace/resume"),
    staleTime: 30_000,
  });
}

export function useSaveBaseResume() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: { resume: ResumeDraft; layout: BaseResumeLayout }) =>
      api<BaseResumeState>("/api/workspace/resume", { method: "PUT", body }),
    onSuccess: (data) => {
      queryClient.setQueryData(BASE_RESUME_KEY, data);
      // The resume feeds matching and the page-shape diagram, and both cache
      // their own view of it. Leaving those alone is how the profile shows a
      // job the resume no longer has.
      void queryClient.invalidateQueries({ queryKey: ["resume-shape"] });
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
    },
  });
}






















export function useUploadBaseResume() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: File | string) => {
      let text = typeof input === "string" ? input.trim() : "";
      if (input instanceof File) {
        const form = new FormData();
        form.append("file", input);
        const extracted = await api<{ text?: string }>("/api/workspace/resume-file", {
          method: "POST",
          body: form,
        });
        text = String(extracted.text ?? "").trim();
      }
      // Mirrors the server's `MIN_IMPORT_CHARS`. Checked here too so a scanned
      // PDF is diagnosed with advice instead of coming back as a 422.
      if (text.length < 200) {
        throw new Error(
          "There isn't enough readable text in that. If it's a scanned PDF, paste the text instead.",
        );
      }
      return api<BaseResumeState & { onboarding?: unknown }>("/api/workspace/resume/upload", {
        method: "POST",
        body: { resume_text: text },
      });
    },
    onSuccess: (data) => {
      queryClient.setQueryData(BASE_RESUME_KEY, data);
      if (data.onboarding) queryClient.setQueryData(["onboarding"], data.onboarding);
      // The resume feeds the profile and the page-shape diagram,
      // and each caches its own view of it.
      void queryClient.invalidateQueries({ queryKey: ["profile"] });
      void queryClient.invalidateQueries({ queryKey: ["resume-shape"] });
    },
  });
}



export function useImportBaseResume() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api<BaseResumeState>("/api/workspace/resume/import", { method: "POST" }),
    onSuccess: (data) => queryClient.setQueryData(BASE_RESUME_KEY, data),
  });
}

export function useUndoBaseResume() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api<BaseResumeState>("/api/workspace/resume/undo", { method: "POST" }),
    onSuccess: (data) => {
      queryClient.setQueryData(BASE_RESUME_KEY, data);
      void queryClient.invalidateQueries({ queryKey: ["resume-shape"] });
    },
  });
}




export function fingerprint(resume: ResumeDraft, layout: BaseResumeLayout): string {
  return JSON.stringify([resume, layout]);
}
