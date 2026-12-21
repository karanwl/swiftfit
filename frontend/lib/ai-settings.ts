"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

/* SETTINGS → AI PROVIDER. SwiftFit has no key of its own: every model call
   goes to the provider chosen here, on the person's own account or on a model
   running on their own machine. Saved keys are never sent back. */

export interface AiProvider {
  id: string;
  label: string;
  key_url: string;
  has_key: boolean;
  needs_key: boolean;
  needs_base_url: boolean;
  base_url: string;
  default_models: { fast?: string; strong?: string };
}

export interface AiSettings {
  ready: boolean;
  active: { provider: string; strong_model: string; fast_model: string } | null;
  choice: { provider: string; fast_model: string; strong_model: string };
  providers: AiProvider[];
  local_base_url_hint: string;
}

export interface AiChoice {
  provider: string;
  api_key?: string;
  base_url?: string;
  fast_model?: string;
  strong_model?: string;
}

export interface AiTestResult {
  ok: boolean;
  provider?: string;
  model?: string;
  message: string;
}

export const AI_SETTINGS_KEY = ["ai-settings"] as const;

export function useAiSettings() {
  return useQuery({
    queryKey: AI_SETTINGS_KEY,
    queryFn: () => api<AiSettings>("/api/settings/ai"),
    staleTime: 30_000,
  });
}

export function useSaveAiSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (choice: AiChoice) => api<AiSettings>("/api/settings/ai", { method: "PUT", body: choice }),
    onSuccess: (next) => {
      queryClient.setQueryData(AI_SETTINGS_KEY, next);
      // The setup checklist has an AI step; let it notice.
      void queryClient.invalidateQueries({ queryKey: ["onboarding"] });
    },
  });
}

export function useTestAiSettings() {
  return useMutation({
    mutationFn: () => api<AiTestResult>("/api/settings/ai/test", { method: "POST" }),
  });
}
