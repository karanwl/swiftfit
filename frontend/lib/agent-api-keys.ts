"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { AI_SETTINGS_KEY } from "./ai-settings";

/* KEYS FOR THE HTTP TOOL API (`/api/v1`). Agents that do not speak MCP — a
   script, an OpenAI or LangChain agent, n8n — call SwiftFit's tools with one
   of these. The key is shown once, when it is created; only its prefix after. */

export interface AgentApiKey {
  id: string;
  name: string;
  prefix: string;
  permissions: string[];
  created_at: string | null;
  last_used_at: string | null;
}

export interface CreatedAgentApiKey extends AgentApiKey {
  key: string;
}

const KEY = ["agent-api-keys"] as const;

export function useAgentApiKeys() {
  return useQuery({
    queryKey: KEY,
    queryFn: () => api<{ keys: AgentApiKey[]; permissions: string[] }>("/api/settings/api-keys"),
    staleTime: 30_000,
  });
}

export function useCreateAgentApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (name: string) =>
      api<CreatedAgentApiKey>("/api/settings/api-keys", { method: "POST", body: { name } }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: KEY });
      // Creating the first key can switch SwiftFit to agent mode.
      void queryClient.invalidateQueries({ queryKey: AI_SETTINGS_KEY });
      void queryClient.invalidateQueries({ queryKey: ["onboarding"] });
    },
  });
}

export function useRevokeAgentApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      api<{ keys: AgentApiKey[] }>(`/api/settings/api-keys/${encodeURIComponent(id)}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });
}
