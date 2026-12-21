"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

/* SETTINGS → AI. Who does the model work: the person's own AI agent (over MCP
   or the HTTP tool API, no key needed), or a provider SwiftFit calls with the
   person's own key or local model. Saved keys are never sent back. */

/** "agent": the person's agent does the model work. "provider": SwiftFit calls
 *  one. "": not chosen yet. */
export type AiMode = "agent" | "provider" | "";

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
  mode: AiMode;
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

export function useSetAiMode() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (mode: Exclude<AiMode, "">) =>
      api<AiSettings>("/api/settings/ai/mode", { method: "PUT", body: { mode } }),
    onSuccess: (next) => {
      queryClient.setQueryData(AI_SETTINGS_KEY, next);
      void queryClient.invalidateQueries({ queryKey: ["onboarding"] });
    },
  });
}

/** True when the person's own agent, not SwiftFit, does the model work. */
export function agentDoesTheWork(settings: AiSettings | undefined): boolean {
  // Only a definite answer: while loading (or on an error) the button keeps
  // its normal behaviour, and the server's 409 still explains itself.
  return settings?.ready === false;
}

export function useTestAiSettings() {
  return useMutation({
    mutationFn: () => api<AiTestResult>("/api/settings/ai/test", { method: "POST" }),
  });
}
