"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";

/** What `/api/settings` says about the tailoring prompt.
 *
 * THE BUILT-IN RULEBOOK IS NOT HERE, and not on the wire either. An empty
 * `tailoring_prompt` is the entire signal for "this account uses the built-in
 * instructions"; the text itself never reaches the browser.
 */
export interface TailoringPromptSettings {
  tailoring_prompt: string;
  tailoring_prompt_is_custom: boolean;
  tailoring_prompt_warnings: string[];
  tailoring_prompt_max_chars: number;
  tailoring_prompt_max_presets: number;
  base_resume: string;
  llm_config: Record<string, unknown>;
}

export interface PromptPreset {
  id: number;
  name: string;
  body: string;
  updated_at: string | null;
}

interface PresetsResponse {
  presets: PromptPreset[];
  max_presets: number;
}

export type PreviewStatus = "pass" | "warn" | "fail";

export interface PromptPreview {
  status: PreviewStatus;
  summary: string;
  problems: string[];
  warnings: string[];
  preview: {
    name: string;
    summary: string;
    role_count: number;
    bullet_count: number;
    skill_groups: string[];
    first_role: { title: string; company: string; bullets: string[] } | null;
  } | null;
  fixture: { resume: string; job_description: string };
}

const KEY = ["settings"] as const;
const PRESETS_KEY = ["settings", "tailoring-prompt-presets"] as const;
const PRESETS_PATH = "/api/settings/tailoring-prompt/presets";

export function useTailoringPrompt() {
  const client = useQueryClient();

  const query = useQuery({
    queryKey: KEY,
    queryFn: () => api<TailoringPromptSettings>("/api/settings"),
    staleTime: 30_000,
  });

  const save = useMutation({
    // THE WHOLE SETTINGS OBJECT, because PUT /api/settings is a whole-object
    // write: `base_resume` and `llm_config` are overwritten by whatever this
    // body carries. Sending only the prompt would blank the other two. See the
    // same trap in the filter rules, which a partial write once emptied.
    mutationFn: (prompt: string) =>
      api<TailoringPromptSettings>("/api/settings", {
        method: "PUT",
        body: {
          base_resume: query.data?.base_resume ?? "",
          llm_config: query.data?.llm_config ?? {},
          tailoring_prompt: prompt,
        },
      }),
    onSuccess: (data) => client.setQueryData(KEY, data),
  });

  // ITS OWN QUERY, NOT PART OF `/api/settings`. The bodies ride along with the
  // list so switching between saved prompts is instant, and this panel is
  // folded shut by default — so an ordinary settings load never pays for them.
  const presets = useQuery({
    queryKey: PRESETS_KEY,
    queryFn: () => api<PresetsResponse>(PRESETS_PATH),
    staleTime: 30_000,
  });

  const savePreset = useMutation({
    mutationFn: (preset: { name: string; body: string }) =>
      api<PresetsResponse>(PRESETS_PATH, { method: "PUT", body: preset }),
    onSuccess: (data) => client.setQueryData(PRESETS_KEY, data),
  });

  const deletePreset = useMutation({
    mutationFn: (id: number) =>
      api<PresetsResponse>(`${PRESETS_PATH}/${id}`, { method: "DELETE" }),
    onSuccess: (data) => client.setQueryData(PRESETS_KEY, data),
  });

  const test = useMutation({
    mutationFn: (prompt: string) =>
      api<PromptPreview>("/api/settings/tailoring-prompt/preview", {
        method: "POST",
        body: { tailoring_prompt: prompt },
      }),
  });

  return { query, save, test, presets, savePreset, deletePreset };
}
