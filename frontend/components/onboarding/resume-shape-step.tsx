"use client";

import { useEffect, useMemo, useState } from "react";
import { Button, Mark, Slip } from "@/components/ui/primitives";
import { errorText } from "@/components/ui/layout";
import {
  DEFAULT_HEADLINE_MODE,
  ENTRY_HEADLINE_SECTIONS,
  LAYOUT_CONTROLS,
  clampEntryLimits,
  entryHeadlinesOn,
  setEntryHeadlines,
  entryLimitValue,
  layoutValue,
  reorder,
  setEntryLimit,
  setSection,
  useSaveResumeShape,
  useShapePreview,
  type Depth,
  type EntryLimit,
  type LayoutControl,
  type LayoutKey,
  type ResumeShape,
  type ResumeLayoutPreferences,
  type ShapeOptions,
  type ShapePreview,
} from "@/lib/resume-shape";


function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}




















interface Props {
  shape: ResumeShape;
  options: ShapeOptions;
  onChange: (next: ResumeShape) => void;
  onSaved: () => void;

  ctaLabel?: string;


  inSettings?: boolean;
}

export function ResumeShapeStep({
  shape,
  options,
  onChange,
  onSaved,
  ctaLabel = "Continue",
  inSettings = false,
}: Props) {
  const save = useSaveResumeShape();
  const custom = shape.mode === "custom";
  const preview = useShapePreview(shape, shape.mode !== "");
  // A cap set under "I'll set it up" is preserved when the reader switches
  // back to auto (so returning restores it), but the writer ignores it there.
  // Saying so, and only when there is something to ignore, is the difference
  // between stored and in force.
  const storedCaps = shape.sections.some(
    (section) => typeof section.max_entries === "number",
  );

  return (
    <div className="space-y-snug">
      <ModeGate mode={shape.mode} onPick={(mode) => onChange({ ...shape, mode })} />

      {custom && (
        <div className="grid gap-section lg:grid-cols-[13rem_1fr]">
          <div className="order-2 lg:order-1">
            <PageDiagram preview={preview.data} pages={shape.max_pages} />
          </div>
          <div className="order-1 space-y-snug lg:order-2">
            <PageLength
              value={shape.max_pages}
              choices={options.pages}
              onPick={(max_pages) => onChange({ ...shape, max_pages })}
            />
            <SectionList shape={shape} options={options} onChange={onChange} />
          </div>
        </div>
      )}

      {shape.mode === "auto" && (
        // LENGTH IS THE USER'S IN BOTH MODES. Auto hands the writer the
        // sections and their depth; it used to also force one page, so a
        // person with a two-page history could not get the second page
        // without taking on every section control. A page budget is not a
        // section decision.
        <PageLength
          value={shape.max_pages}
          choices={options.pages}
          onPick={(max_pages) => onChange({ ...shape, max_pages })}
        />
      )}

      {shape.mode === "auto" && (
        <Slip tone="pen">
          {/* A CEILING, NOT A FILL. The writer stops when the evidence runs
              out; claiming a "full page" promised padding the contract does not
              provide, and it contradicted the page budget the reader picks
              below (which may be two). */}
          Every resume is written to fit up to {shape.max_pages === 1 ? "one page" : `${shape.max_pages} pages`},
          with the sections and depth chosen for the job you are applying to.
          {/* THE SECOND SENTENCE IS FOR THE WIZARD ONLY. "You can switch to
              setting it yourself at any time in Settings" is orientation for
              someone who has not been to Settings yet; read IN Settings, beside
              the control it is describing, it points at the page it is printed
              on. `inSettings` already draws this distinction for the footnote
              below — this line had simply been missed. */}
          {!inSettings && " You can switch to setting it yourself at any time in Settings."}
        </Slip>
      )}

      {shape.mode === "auto" && storedCaps && (
        <p className="text-micro text-ink-4">
          Any counts you set per section are kept but ignored while the app decides.
        </p>
      )}

      <HeadlineControl shape={shape} options={options} onChange={onChange} />
      <SavedLayoutControls controls={options.layout} shape={shape} onChange={onChange} />

      {save.error && <Slip tone="stamp">{errorText(save.error, "Couldn't save that.")}</Slip>}

      <div className="flex flex-wrap items-center gap-snug pt-1">
        <Button
          variant="primary"
          loading={save.isPending}
          disabled={shape.mode === "" || (shape.headline_mode === "custom" && !shape.custom_headline?.trim())}
          // The picker only offers legal numbers, but a cap can also arrive
          // stored from before the server's bounds moved. Reconciling it here
          // is what makes "a count outside the bounds cannot be saved" true of
          // the payload and not only of the widget.
          onClick={() =>
            save.mutate(clampEntryLimits(shape, options.entry_limits), { onSuccess: onSaved })
          }
        >
          {ctaLabel}
        </Button>
        {shape.mode === "" && (
          <p className="text-meta text-ink-3">Pick one of the two above to continue.</p>
        )}
      </div>

      <p className="text-meta text-ink-4">
        <Mark>{inSettings ? "Takes effect next run" : "Changeable later"}</Mark>{" "}
        <span className="align-middle">
          {inSettings
            ? "Resumes already tailored keep the shape they were written with."
            : "This applies to every resume tailored from here on, and it all lives in Settings afterwards."}
        </span>
      </p>
    </div>
  );
}

/* ------------------------------------------------------------------- gate */









function ModeGate({ mode, onPick }: { mode: string; onPick: (mode: "auto" | "custom") => void }) {
  const choices = [
    {
      value: "auto" as const,
      title: "Let the app decide",
      // The same claim as the slip below, and it was wrong the same way: auto
      // does not fill a page (the writer stops when the evidence does) and it
      // does not pick the length either — the reader does, right above.
      body: "The sections and the depth of each chosen to suit the job you are applying to, up to the length you pick.",
      note: "Recommended",
    },
    {
      value: "custom" as const,
      title: "I'll set it up",
      body: "Choose the length, which sections appear, the order they appear in, how much each one says, and how many entries each may use.",
      note: "You decide",
    },
  ];
  return (
    <fieldset>
      <legend className="sr-only">Who decides the shape of your resume</legend>
      <div className="grid gap-tight sm:grid-cols-2">
        {choices.map((choice) => {
          const active = mode === choice.value;
          return (
            <button
              key={choice.value}
              type="button"
              aria-pressed={active}
              onClick={() => onPick(choice.value)}
              className={cx(
                "rounded-s border p-4 text-left transition-colors",
                active
                  ? "border-pen-border bg-pen-soft"
                  : "border-rule bg-field-2 hover:border-rule-strong",
              )}
            >
              <span className="flex items-center gap-2">
                <span
                  aria-hidden
                  className={cx(
                    "h-3 w-3 shrink-0 rounded-full border",
                    active ? "border-pen bg-pen" : "border-rule-strong",
                  )}
                />
                <span className="font-display text-section font-semibold text-ink">
                  {choice.title}
                </span>
              </span>
              <span className="mt-1.5 block text-meta text-ink-2">{choice.body}</span>
              <span className="mt-2 block">
                <Mark tone={active ? "pen" : "neutral"}>{choice.note}</Mark>
              </span>
            </button>
          );
        })}
      </div>
    </fieldset>
  );
}

/* --------------------------------------------------------------- controls */

/**
 * HEADLINES: the line under the name, and the line under each job and project.
 *
 * A headline tells a reader who reads nothing else what the candidate works
 * with — the stack, the domain, the scale — so they are on by default and
 * written for each posting. Each place can be switched off on its own.
 */
function HeadlineControl({ shape, options, onChange }: {
  shape: ResumeShape;
  options: ShapeOptions;
  onChange: (next: ResumeShape) => void;
}) {
  const mode = shape.headline_mode ?? DEFAULT_HEADLINE_MODE;
  const choices = [
    { value: "written", label: "Job title + key skills", hint: "Written for each posting from your resume, e.g. “Data Engineer | Python · Spark · AWS”." },
    { value: "job_title", label: "Job title only", hint: "Use the role from each posting." },
    { value: "skills_only", label: "Key skills only", hint: "Use relevant skills from your resume, without a job title." },
    { value: "custom", label: "My headline", hint: "Use the same line on every tailored resume." },
    { value: "none", label: "No headline", hint: "Show only your name and contact details." },
  ] as const;
  const sections = options.entry_headlines?.length ? options.entry_headlines : ENTRY_HEADLINE_SECTIONS;
  return (
    <fieldset className="space-y-tight border-t border-rule pt-4">
      <legend className="font-display text-section font-semibold text-ink">Headlines</legend>
      <p className="text-meta text-ink-2">
        A short line a recruiter reads before any bullet: your stack, domain or scale. Written for each
        posting from what your resume states, and editable on every tailored resume.
      </p>
      <p className="font-display text-micro font-semibold tracking-wide text-ink-3">UNDER YOUR NAME</p>
      <div className="grid gap-tight sm:grid-cols-2">
        {choices.map((choice) => (
          <label key={choice.value} className={cx(
            "flex cursor-pointer gap-2 rounded-s border p-3 text-meta transition-colors",
            mode === choice.value ? "border-pen-border bg-pen-soft text-ink" : "border-rule bg-field-2 text-ink-2 hover:border-rule-strong",
          )}>
            <input
              type="radio"
              name="resume-headline-mode"
              value={choice.value}
              checked={mode === choice.value}
              onChange={() => onChange({ ...shape, headline_mode: choice.value })}
              className="mt-1 accent-pen"
            />
            <span><span className="block font-semibold">{choice.label}</span><span className="block text-micro">{choice.hint}</span></span>
          </label>
        ))}
      </div>
      {mode === "custom" && (
        <label className="block max-w-xl text-meta font-medium text-ink">
          Headline for every tailored resume
          <input
            type="text"
            maxLength={80}
            value={shape.custom_headline ?? ""}
            onChange={(event) => onChange({ ...shape, custom_headline: event.target.value })}
            placeholder="e.g. Operations and reporting specialist"
            className="mt-1 block w-full rounded-s border border-rule-strong bg-field-2 px-3 py-2 text-body text-ink"
          />
          <span className="mt-1 block text-micro font-normal text-ink-3">Use a title you can substantiate from your experience. Maximum 80 characters.</span>
        </label>
      )}
      <p className="pt-1 font-display text-micro font-semibold tracking-wide text-ink-3">UNDER JOBS AND PROJECTS</p>
      <div className="flex flex-wrap gap-x-section gap-y-tight">
        {sections.map((section) => (
          <label key={section.key} className="flex cursor-pointer items-center gap-2 text-meta text-ink">
            <input
              type="checkbox"
              checked={entryHeadlinesOn(shape, section.key)}
              onChange={(event) => onChange(setEntryHeadlines(shape, section.key, event.target.checked))}
              className="accent-pen"
            />
            {section.label}
          </label>
        ))}
      </div>
      <p className="text-micro text-ink-3">
        Each line names only tools and facts your resume states for that same job or project.
      </p>
    </fieldset>
  );
}

function PageLength({
  value,
  choices,
  onPick,
}: {
  value: number;
  choices: ShapeOptions["pages"];
  onPick: (value: number) => void;
}) {
  return (
    <div>
      <p className="font-display text-micro font-semibold tracking-wide text-ink-3">LENGTH</p>
      <div className="mt-1.5 flex flex-wrap gap-tight">
        {choices.map((choice) => (
          <button
            key={choice.value}
            type="button"
            aria-pressed={value === choice.value}
            onClick={() => onPick(choice.value)}
            className={cx(
              "rounded-s border px-3 py-2 text-left transition-colors",
              value === choice.value
                ? "border-pen-border bg-pen-soft text-ink"
                : "border-rule bg-field-2 text-ink-2 hover:border-rule-strong",
            )}
          >
            <span className="block text-meta font-medium">{choice.label}</span>
            <span className="block text-micro text-ink-3">{choice.hint}</span>
          </button>
        ))}
      </div>
    </div>
  );
}

function SectionList({
  shape,
  options,
  onChange,
}: {
  shape: ResumeShape;
  options: ShapeOptions;
  onChange: (next: ResumeShape) => void;
}) {
  const meta = useMemo(
    () => Object.fromEntries(options.sections.map((section) => [section.key, section])),
    [options.sections],
  );
  // Which sections take an entry ceiling comes only from the served
  // vocabulary; the presence of `max_entries` on a section is not a signal,
  // since the server now echoes it as `null` on every section.
  const limits = useMemo(
    () => new Map((options.entry_limits ?? []).map((limit) => [limit.key, limit])),
    [options.entry_limits],
  );
  // The note under the list is owed only where a ceiling can actually be set:
  // a switched-off section draws no control to explain.
  const offersCaps = shape.sections.some(
    (section) => section.enabled && limits.has(section.key),
  );
  return (
    <div>
      <div className="flex items-baseline justify-between">
        <p className="font-display text-micro font-semibold tracking-wide text-ink-3">SECTIONS</p>
        <p className="text-micro text-ink-4">Top of the page first</p>
      </div>
      <ul className="mt-1.5 divide-y divide-rule border border-rule bg-field-2">
        {shape.sections.map((section, index) => {
          const info = meta[section.key];
          if (!info) return null;
          const required = options.required_sections.includes(section.key);
          const limit = limits.get(section.key) ?? null;
          return (
            /* The controls stack under their section rather than sitting
               inline on the row. The depth picker is three buttons wide, the
               count picker up to nine, and the hints are full sentences;
               competing for one flex line squeezed the label to a single word
               per line at this column width. Stacking is predictable at every
               width, and each picker indents to sit under its own section
               rather than floating. */
            <li key={section.key} className="px-3 py-2.5">
              <div className="flex items-start gap-2.5">
                <span className="flex shrink-0 flex-col pt-0.5">
                  <MoveButton
                    label={`Move ${info.label} up`}
                    disabled={index === 0}
                    onClick={() => onChange(reorder(shape, section.key, -1))}
                  >
                    ▲
                  </MoveButton>
                  <MoveButton
                    label={`Move ${info.label} down`}
                    disabled={index === shape.sections.length - 1}
                    onClick={() => onChange(reorder(shape, section.key, 1))}
                  >
                    ▼
                  </MoveButton>
                </span>

                <label className="flex min-w-0 flex-1 items-start gap-2.5">
                  <input
                    type="checkbox"
                    className="mt-0.5 shrink-0"
                    checked={section.enabled}
                    disabled={required}
                    onChange={(event) =>
                      onChange(setSection(shape, section.key, { enabled: event.target.checked }))
                    }
                  />
                  <span className="min-w-0">
                    <span className="flex flex-wrap items-center gap-x-2 text-meta font-medium text-ink">
                      {info.label}
                      {required && <Mark>Always on</Mark>}
                    </span>
                    <span
                      className={cx(
                        "mt-0.5 block text-micro",
                        section.enabled ? "text-ink-3" : "text-ink-4",
                      )}
                    >
                      {section.enabled ? info.hint : "Left off the resume entirely"}
                    </span>
                  </span>
                </label>
              </div>

              {section.enabled && (info.depth || limit) && (
                <div className="mt-2 space-y-2 pl-[3.1rem]">
                  {info.depth && (
                    <DepthPicker
                      value={section.depth}
                      choices={options.depths}
                      label={info.label}
                      onPick={(depth) => onChange(setSection(shape, section.key, { depth }))}
                    />
                  )}
                  {limit && (
                    <EntryLimitPicker
                      limit={limit}
                      value={entryLimitValue(section, limit)}
                      onChange={(value) => onChange(setEntryLimit(shape, section.key, value))}
                    />
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ul>

      {offersCaps && (
        // One note for all three controls. Repeating it per section would add
        // thirty words of the same reassurance; saying it once, where the
        // ceilings are, is what makes "a maximum" audible over "a target".
        <p className="mt-1.5 text-micro text-ink-4">
          A ceiling, not a target: the writer still keeps only the entries that earn their place,
          and the page is measured the same way either way.
        </p>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- entry caps */

/**
 * HOW MANY ENTRIES A SECTION MAY CARRY.
 *
 * Every legal number is a button because the range is small and the ceiling IS
 * the decision — one press, no parsing. A free-text field would add only a way
 * to type a number the server clamps or drops, which is a control lying about
 * what it saved; here the offered set and the enforceable set are the same set,
 * served by the backend.
 *
 * "No cap" is the dynamic state the mode gate calls "the app decides". It
 * clears the ceiling rather than setting it to the largest legal number,
 * because "as many as fit" and "no more than eight" are different instructions
 * to the writer even when they happen to produce the same page today.
 */
function EntryLimitPicker({
  limit,
  value,
  onChange,
}: {
  limit: EntryLimit;
  value: number | null;
  onChange: (value: number | null) => void;
}) {
  const numbers: number[] = [];
  for (let n = limit.min; n <= limit.max; n += 1) numbers.push(n);

  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <span className="text-micro text-ink-3">Show at most</span>
      <span
        role="group"
        aria-label={`Maximum ${limit.label.toLowerCase()}`}
        className="flex flex-wrap divide-x divide-rule border border-rule"
      >
        {numbers.map((n) => (
          <LimitButton
            key={n}
            active={value === n}
            label={`At most ${n}`}
            onClick={() => onChange(n)}
          >
            {n}
          </LimitButton>
        ))}
        <LimitButton
          active={value === null}
          label="No cap"
          onClick={() => onChange(null)}
        >
          No cap
        </LimitButton>
      </span>
      {/* Zero is a real instruction on the sections that allow it — the section
          is dropped — and a reader picking it deserves to be told that rather
          than discovering it in the finished document. */}
      {value === 0 && (
        <span className="text-micro text-ink-4">Nothing from this section</span>
      )}
    </div>
  );
}

/** A segment of a count picker. `aria-pressed` is what carries the selection;
 *  the visible number is its own label, and `label` spells the choice out for
 *  a screen reader that never sees the "Show at most" caption in context. */
function LimitButton({
  active,
  label,
  onClick,
  children,
}: {
  active: boolean;
  label: string;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      aria-label={label}
      onClick={onClick}
      className={cx(
        "min-w-7 px-1.5 py-1 font-display text-micro font-semibold tabular-nums transition-colors",
        active ? "bg-pen-soft text-pen-strong" : "text-ink-3 hover:text-ink",
      )}
    >
      {children}
    </button>
  );
}

function MoveButton({
  label,
  disabled,
  onClick,
  children,
}: {
  label: string;
  disabled: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
      className={cx(
        "h-4 w-5 text-micro leading-none transition-colors",
        disabled ? "text-ink-4/30" : "text-ink-3 hover:text-pen",
      )}
    >
      {children}
    </button>
  );
}

function DepthPicker({
  value,
  choices,
  label,
  onPick,
}: {
  value: Depth;
  choices: ShapeOptions["depths"];
  label: string;
  onPick: (depth: Depth) => void;
}) {
  return (
    <span className="flex shrink-0 border border-rule" role="group" aria-label={`${label} depth`}>
      {choices.map((choice) => (
        <button
          key={choice.value}
          type="button"
          title={choice.hint}
          aria-pressed={value === choice.value}
          onClick={() => onPick(choice.value)}
          className={cx(
            "px-2 py-1 font-display text-micro font-semibold tracking-wide transition-colors",
            value === choice.value
              ? "bg-pen-soft text-pen-strong"
              : "text-ink-3 hover:text-ink",
          )}
        >
          {choice.label}
        </button>
      ))}
    </span>
  );
}

/* ------------------------------------------------------- saved typography */

/**
 * The saved type size, margins and leading — the four numbers that are page
 * geometry rather than structure.
 *
 * THEY LIVE HERE RATHER THAN ONLY ON THE RESUME because the writer has to
 * know them while it plans: a bullet that fits at 10pt/0.5in overflows at
 * 12pt/0.4in, and a page measured after the fact cannot un-write it. Saving
 * them here means every new run starts at the numbers the reader chose, and
 * the per-resume sliders stay what they always were — the editor for one
 * document.
 *
 * Each control shows the value it will save, and the renderer's default
 * beside it, so "I never touched this" is visible rather than inferred.
 */
function SavedLayoutControls({
  controls,
  shape,
  onChange,
}: {
  controls?: LayoutControl[];
  shape: ResumeShape;
  onChange: (next: ResumeShape) => void;
}) {
  const offered = controls?.length ? controls : LAYOUT_CONTROLS;
  const set = (key: LayoutKey, value: number) =>
    onChange({ ...shape, layout: { ...(shape.layout ?? {}), [key]: value } });
  const moved = offered.some(
    (control) => layoutValue(shape, control) !== control.default,
  );

  return (
    <div className="border border-rule bg-field-2 p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <p className="font-display text-micro font-semibold tracking-wide text-ink-3">
          TYPE &amp; MARGINS
        </p>
        {moved ? (
          <button
            type="button"
            onClick={() => onChange({ ...shape, layout: {} })}
            className="hit-target hit-auto text-micro text-ink-3 underline decoration-dotted underline-offset-2 hover:text-ink-1"
          >
            Reset to defaults
          </button>
        ) : (
          <p className="text-micro text-ink-4">The defaults every resume starts from</p>
        )}
      </div>

      <div className="mt-2 grid gap-3 sm:grid-cols-2">
        {offered.map((control) => {
          const value = layoutValue(shape, control);
          const defaulted = value === control.default;
          return (
            <label key={control.key} className="block text-meta">
              <span className="flex items-baseline justify-between gap-2">
                <span className="text-ink-3">{control.label}</span>
                <span
                  className={cx(
                    "tabular-nums",
                    defaulted ? "text-ink-2" : "font-medium text-ink-1",
                  )}
                >
                  {formatLayoutValue(control, value)}
                </span>
              </span>
              <input
                type="range"
                min={control.min}
                max={control.max}
                step={control.step}
                value={value}
                aria-label={control.label}
                onChange={(event) => set(control.key, Number(event.target.value))}
                className="mt-1 w-full"
              />
              <span className="mt-0.5 block text-micro text-ink-4">
                Default {formatLayoutValue(control, control.default)}
              </span>
            </label>
          );
        })}
      </div>
    </div>
  );
}

/** `10pt`, `0.5in`, `1.05×` — trailing zeros dropped so the number reads as
 *  the one the server stores rather than as its precision. */
function formatLayoutValue(control: LayoutControl, value: number) {
  const text = control.step < 1
    ? value.toFixed(2).replace(/\.?0+$/, "")
    : value.toFixed(0);
  return `${text}${control.suffix}`;
}

/* -------------------------------------------------------------- the sheet */

const BAND_TONES: Record<string, string> = {
  header: "bg-ink-4/25",
  summary: "bg-pen/45",
  skills: "bg-pen/30",
  experience: "bg-pen/60",
  projects: "bg-pen/40",
  education: "bg-pen/25",
  certifications: "bg-pen/20",
};










function PageDiagram({ preview, pages }: { preview: ShapePreview | undefined; pages: number }) {
  // The sheet always draws the full page budget; content fills from the top.
  const fill = preview?.fill ?? 0;
  const over = Math.max(0, fill - 1);
  const bands = preview?.bands ?? [];

  return (
    /* Capped on a phone. At full width a letter-proportioned sheet is ~500px
       tall and becomes the loudest thing on a screen whose actual job is the
       controls above it; on the two-page setting it would be a thousand. */
    <div className="mx-auto max-w-[11rem] sm:max-w-[13rem] lg:sticky lg:top-6 lg:mx-0 lg:max-w-none">
      <div
        className="relative w-full overflow-hidden rounded-s border border-rule bg-field"
        style={{ aspectRatio: `8.5 / ${11 * pages}` }}
        role="img"
        aria-label={
          preview
            ? `Page preview: ${Math.round(fill * 100)} percent of ${pages} page${pages > 1 ? "s" : ""} filled`
            : "Page preview loading"
        }
      >
        <div className="absolute inset-[6%] flex flex-col gap-[2px]">
          {bands.map((band) => (
            <div
              key={band.key}
              title={`${band.label}: ${Math.round(band.share * 100)}% of the page`}
              style={{ flexGrow: band.share * Math.min(1, fill), flexBasis: 0 }}
              className={cx("min-h-[2px] w-full rounded-[1px]", BAND_TONES[band.key] ?? "bg-pen/30")}
            />
          ))}
          {/* Whatever the content is short of the budget, as empty stock. */}
          {fill < 1 && <div style={{ flexGrow: 1 - fill, flexBasis: 0 }} aria-hidden />}
        </div>

        {over > 0 && (
          <div
            aria-hidden
            className="absolute inset-x-0 bottom-0 border-t border-stamp-border bg-stamp-soft"
            style={{ height: `${Math.min(40, (over / (1 + over)) * 100)}%` }}
          />
        )}
      </div>

      <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 font-mono text-micro text-ink-3">
        <dt>fill</dt>
        <dd className={cx("text-right", over > 0 ? "text-stamp" : "text-ink")}>
          {preview ? `${Math.round(fill * 100)}%` : "-"}
        </dd>
        <dt>type</dt>
        <dd className="text-right text-ink">{preview ? `${preview.font_size_pt}pt` : "-"}</dd>
        <dt>margin</dt>
        <dd className="text-right text-ink">{preview ? `${preview.margin_in}in` : "-"}</dd>
      </dl>

      {preview && !preview.fits && (
        <p className="mt-2 text-micro text-stamp">
          Past {pages === 1 ? "one page" : `${pages} pages`}. The strongest evidence is kept and the
          rest is cut when the resume is written.
        </p>
      )}
      {preview && !preview.from_resume && (
        <p className="mt-2 text-micro text-ink-4">
          Drawn from a typical resume. Yours will be measured once it is parsed.
        </p>
      )}
    </div>
  );
}
