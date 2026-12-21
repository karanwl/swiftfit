"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";












export type ShapeMode = "auto" | "custom" | "";
export type Depth = "brief" | "standard" | "detailed";

export interface ShapeSection {
  key: string;
  enabled: boolean;
  depth: Depth;
  //: A ceiling on how many entries this section may carry, or `null` for
  //: dynamic. Only the keys the server names in `options.entry_limits` accept
  //: one; on every other section the server holds it at `null`.
  max_entries?: number | null;
}

/**
 * ONE SECTION'S ENTRY CEILING, WITH THE BOUNDS THE SERVER ENFORCES.
 *
 * `min`/`max` come from `/api/workspace/resume-shape` and are the same bounds the
 * server clamps a stored count to on write, so the control can offer every
 * legal number and nothing else. There is no `default`: `null` is not a
 * vocabulary value, it is the dynamic state the control spells "No cap".
 */
export interface EntryLimit {
  key: string;
  label: string;
  min: number;
  max: number;
}

export type LayoutKey =
  | "font_size_pt"
  | "margin_vertical_in"
  | "margin_horizontal_in"
  | "line_spacing";

export interface ResumeLayoutPreferences {
  font_size_pt?: number;
  margin_vertical_in?: number;
  margin_horizontal_in?: number;
  line_spacing?: number;
}

/**
 * ONE SAVED TYPOGRAPHY CONTROL, WITH THE BOUNDS THE SERVER ENFORCES.
 *
 * `min`/`max`/`step` are served by `/api/workspace/resume-shape` from
 * `resume_shape.LAYOUT_BOUNDS` — the same tuple `_normalized_layout` clamps to
 * on every write — and `default` is what an unset field renders at. Drawing a
 * range from a number invented here would let the reader choose 14.5pt and
 * silently receive 14pt, which is a control that lies about what it did.
 */
export interface LayoutControl {
  key: LayoutKey;
  label: string;
  suffix: string;
  min: number;
  max: number;
  step: number;
  default: number;
}

/**
 * The shape of the served controls, used only when the API response predates
 * the `layout` field. The served list always wins; this exists so a stale
 * response shows the four controls rather than none.
 */
export const LAYOUT_CONTROLS: LayoutControl[] = [
  { key: "font_size_pt", label: "Text size", suffix: "pt", min: 9.5, max: 14, step: 0.25, default: 10 },
  { key: "margin_vertical_in", label: "Top/bottom margin", suffix: "in", min: 0.3, max: 0.5, step: 0.01, default: 0.5 },
  { key: "margin_horizontal_in", label: "Left/right margin", suffix: "in", min: 0.3, max: 0.5, step: 0.01, default: 0.5 },
  { key: "line_spacing", label: "Line spacing", suffix: "×", min: 0.95, max: 1.15, step: 0.01, default: 1 },
];

/** The value a control shows: the saved one, or the renderer's default. */
export function layoutValue(shape: ResumeShape, control: LayoutControl): number {
  const saved = shape.layout?.[control.key];
  return typeof saved === "number" && Number.isFinite(saved) ? saved : control.default;
}

export interface ResumeShape {
  mode: ShapeMode;
  max_pages: number;
  sections: ShapeSection[];
  layout?: ResumeLayoutPreferences;
  headline_mode?: HeadlineMode;
  custom_headline?: string;
  //: Per section: does each job / project get a headline line under its
  //: title? Missing keys are on — the server's default.
  entry_headlines?: Partial<Record<EntryHeadlineKey, boolean>>;
}

/**
 * THE LINE UNDER THE NAME. `written` is the run's own: the posting's role and
 * the few skills from the resume that matter most to it. The server's default.
 */
export type HeadlineMode = "written" | "job_title" | "skills_only" | "custom" | "none";
export const DEFAULT_HEADLINE_MODE: HeadlineMode = "written";

export type EntryHeadlineKey = "experience" | "projects";

/** Used only when the API response predates `options.entry_headlines`. */
export const ENTRY_HEADLINE_SECTIONS: { key: EntryHeadlineKey; label: string }[] = [
  { key: "experience", label: "Under each job" },
  { key: "projects", label: "Under each project" },
];

/** Whether a section's entries get headlines; on unless switched off. */
export function entryHeadlinesOn(shape: ResumeShape, key: string): boolean {
  return shape.entry_headlines?.[key as EntryHeadlineKey] ?? true;
}

export function setEntryHeadlines(shape: ResumeShape, key: string, on: boolean): ResumeShape {
  return { ...shape, entry_headlines: { ...(shape.entry_headlines ?? {}), [key]: on } };
}

export interface ShapeOptions {
  sections: { key: string; label: string; depth: boolean; hint: string; required?: boolean }[];
  depths: { value: Depth; label: string; hint: string }[];
  pages: { value: number; label: string; hint: string }[];
  //: Optional so a response from before the saved typography shipped still
  //: renders; the component falls back to `LAYOUT_CONTROLS`.
  layout?: LayoutControl[];
  /**
   * Which sections take an entry ceiling, and the bounds each accepts. Unlike
   * `layout` there is NO local fallback list: a count control drawn from
   * numbers the server does not honour would save, clamp, and silently
   * revert — the "control that lies about what it did" the served bounds exist
   * to prevent. A response with no `entry_limits` gets no count controls.
   */
  entry_limits?: EntryLimit[];
  //: The sections whose entries can carry a headline, with their labels.
  entry_headlines?: { key: EntryHeadlineKey; label: string }[];
  required_sections: string[];
}

export interface ShapeResponse {
  shape: ResumeShape;
  chosen: boolean;
  options: ShapeOptions;
}


export interface PreviewBand {
  key: string;
  label: string;
  height_pt: number;
  share: number;
}

export interface ShapePreview {
  bands: PreviewBand[];
  pages: number;
  estimated_pages: number;

  fill: number;
  fits: boolean;
  font_size_pt: number;
  margin_in: number;
  margin_vertical_in: number;
  margin_horizontal_in: number;
  line_spacing: number;
  reason: string;


  from_resume: boolean;
}

export const SHAPE_KEY = ["resume-shape"];

export function useResumeShape() {
  return useQuery({
    queryKey: SHAPE_KEY,
    queryFn: () => api<ShapeResponse>("/api/workspace/resume-shape"),
    staleTime: 30_000,
  });
}

export function useSaveResumeShape() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (shape: ResumeShape) =>
      api<ShapeResponse>("/api/workspace/resume-shape", { method: "PUT", body: shape }),
    onSuccess: (data) => {
      queryClient.setQueryData(SHAPE_KEY, data);
      // The wizard's step list keys on whether this was answered.
      void queryClient.invalidateQueries({ queryKey: ["onboarding"] });
    },
  });
}









export function useShapePreview(shape: ResumeShape | null, enabled = true) {
  return useQuery({
    queryKey: ["resume-shape", "preview", shape],
    queryFn: () => api<ShapePreview>("/api/workspace/resume-shape/preview", {
      method: "POST",
      body: shape,
    }),
    enabled: enabled && Boolean(shape),
    staleTime: Infinity,
    placeholderData: (previous) => previous,
  });
}

/* ------------------------------------------------------------ pure helpers */


export function reorder(shape: ResumeShape, key: string, direction: -1 | 1): ResumeShape {
  const sections = [...shape.sections];
  const from = sections.findIndex((section) => section.key === key);
  const to = from + direction;
  const moving = sections[from];
  const displaced = sections[to];
  if (!moving || !displaced) return shape;
  sections[from] = displaced;
  sections[to] = moving;
  return { ...shape, sections };
}

export function setSection(
  shape: ResumeShape,
  key: string,
  patch: Partial<ShapeSection>,
): ResumeShape {
  return {
    ...shape,
    sections: shape.sections.map((section) =>
      section.key === key ? { ...section, ...patch } : section,
    ),
  };
}

/* ------------------------------------------------------------- entry caps */

/** The served ceiling for a section, or `null` when it takes no count. */
export function entryLimitFor(
  limits: EntryLimit[] | undefined,
  key: string,
): EntryLimit | null {
  return limits?.find((limit) => limit.key === key) ?? null;
}

/**
 * An integer inside the served bounds, or `null` for dynamic.
 *
 * Booleans, strings, `NaN` and infinities are not counts and clear the cap.
 * A fraction is rounded rather than passed through: the server stores only
 * integers and ignores a float, so sending `3.6` would read as "no cap" and
 * silently uncap a section the reader had capped.
 */
function coerceEntryLimit(value: unknown, limit: EntryLimit): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.min(limit.max, Math.max(limit.min, Math.round(value)));
}

/**
 * The value a count control shows: the saved ceiling reconciled with the
 * bounds the server serves now, or `null` for dynamic. A number stored before
 * the bounds moved reads as the legal ceiling rather than as a selection the
 * server cannot honour.
 */
export function entryLimitValue(
  section: ShapeSection,
  limit: EntryLimit,
): number | null {
  return coerceEntryLimit(section.max_entries, limit);
}

/** Set or clear one section's ceiling. `null` clears it back to dynamic. */
export function setEntryLimit(
  shape: ResumeShape,
  key: string,
  value: number | null,
): ResumeShape {
  return {
    ...shape,
    sections: shape.sections.map((section) =>
      section.key === key ? { ...section, max_entries: value } : section,
    ),
  };
}

/**
 * Every saved ceiling reconciled with the bounds the server serves now.
 *
 * The picker can only emit legal numbers, so this exists for the shape that
 * arrived some other way: a preference stored before the bounds moved, or a
 * payload assembled by hand. Sections with no vocabulary are left exactly as
 * they are — a count on a section that does not take one is the server's
 * business, not something for the browser to invent or delete.
 */
export function clampEntryLimits(
  shape: ResumeShape,
  limits: EntryLimit[] | undefined,
): ResumeShape {
  if (!limits?.length) return shape;
  return {
    ...shape,
    sections: shape.sections.map((section) => {
      const limit = entryLimitFor(limits, section.key);
      if (!limit) return section;
      const value = coerceEntryLimit(section.max_entries, limit);
      return value === (section.max_entries ?? null) ? section : { ...section, max_entries: value };
    }),
  };
}
