"use client";

import { useEffect, useState } from "react";
import { Collapsible, SkeletonList, errorText } from "@/components/ui/layout";
import { Button, Mark, Slip } from "@/components/ui/primitives";
import { controlClass } from "@/components/ui/field";
import {
  useTailoringPrompt,
  type PromptPreset,
  type PromptPreview,
  type PreviewStatus,
} from "@/lib/tailoring-prompt";

/* THE BUILT-IN RULEBOOK IS NEVER SHOWN. An empty editor means "this account
   uses SwiftFit's instructions", and writing anything replaces them wholesale.
   That is why the empty state has to SAY so rather than just look blank: an
   empty box with no caption reads as "you have no instructions", which is the
   opposite of what is true. */

const TONE: Record<PreviewStatus, "pass" | "pen" | "stamp"> = {
  pass: "pass",
  warn: "pen",
  fail: "stamp",
};

const LABEL: Record<PreviewStatus, string> = {
  pass: "Valid",
  warn: "Needs repair",
  fail: "Invalid",
};

const PLACEHOLDER =
  "You are using SwiftFit's built-in instructions.\n\n" +
  "Type here to write your own instead — how the summary should open, what earns a " +
  "bullet, the words to avoid. Whatever you write replaces the built-in rules " +
  "entirely; the required output format is added automatically, so you never have " +
  "to describe it.";

export function TailoringPromptSettings() {
  const { query, save, test, presets, savePreset, deletePreset } = useTailoringPrompt();
  const data = query.data;

  const [draft, setDraft] = useState<string | null>(null);
  const [result, setResult] = useState<PromptPreview | null>(null);
  const [saved, setSaved] = useState(false);
  const [presetName, setPresetName] = useState("");

  useEffect(() => {
    if (!data || draft !== null) return;
    setDraft(data.tailoring_prompt);
  }, [data, draft]);

  if (query.isPending || !data || draft === null) {
    return <SkeletonList rows={2} />;
  }

  const saveList = presets.data?.presets ?? [];
  const usingBuiltIn = draft.trim().length === 0;
  const dirty = draft !== data.tailoring_prompt;
  const over = draft.length > data.tailoring_prompt_max_chars;
  const storedWarnings = dirty ? [] : data.tailoring_prompt_warnings;
  const atPresetCap =
    saveList.length >= (presets.data?.max_presets ?? data.tailoring_prompt_max_presets) &&
    !saveList.some((preset) => preset.name === presetName.trim());

  const applyDraft = (next: string) => {
    setDraft(next);
    setResult(null);
    setSaved(false);
  };

  return (
    <Collapsible
      title="Tailoring instructions"
      summary={data.tailoring_prompt_is_custom ? <Mark tone="pen">Custom</Mark> : "Built-in"}
    >
      <div className="space-y-snug">
        <p className="max-w-prose text-meta text-ink-2">
          The rules the writer follows when it tailors your resume to a job. Write your own
          and every resume you tailor from now on follows them instead of ours. The required
          output format is added after your text on every run, so a resume that comes back in
          the wrong shape is repaired before you see it.
        </p>
        <p className="max-w-prose text-meta text-flag">
          With your own instructions, the resume is written in one step and SwiftFit&apos;s
          built-in checks do not run, including the check that every claim comes from your
          resume. Read each result before you send it. Clear the box to go back to the built-in
          process.
        </p>

        {saveList.length > 0 && (
          <PresetBar
            presets={saveList}
            activeBody={draft}
            busyId={deletePreset.isPending ? deletePreset.variables ?? null : null}
            onApply={applyDraft}
            onDelete={(id) => deletePreset.mutate(id)}
          />
        )}

        <label className="block">
          <span className="caption">Your instructions</span>
          <textarea
            value={draft}
            spellCheck={false}
            placeholder={PLACEHOLDER}
            onChange={(event) => applyDraft(event.target.value)}
            /* Monospace and tall: a rulebook is a long structured document, and
               a proportional control makes its paragraph breaks unreadable. */
            className={`${controlClass} mt-1 min-h-100 py-2 font-mono text-meta leading-relaxed`}
          />
        </label>

        <div className="flex flex-wrap items-center gap-tight text-meta text-ink-3">
          <span className={over ? "text-stamp" : undefined}>
            {draft.length.toLocaleString()} / {data.tailoring_prompt_max_chars.toLocaleString()} characters
          </span>
          {usingBuiltIn && <span>· using the built-in instructions</span>}
        </div>

        {over && (
          <Slip tone="stamp">
            This is longer than the maximum. Anything past{" "}
            {data.tailoring_prompt_max_chars.toLocaleString()} characters is cut when you save.
          </Slip>
        )}

        {saved && !dirty && <Slip tone="pass">Saved. This applies to the next resume you tailor.</Slip>}
        {save.isError && <Slip tone="stamp">{errorText(save.error, "That did not save.")}</Slip>}
        {savePreset.isError && (
          <Slip tone="stamp">{errorText(savePreset.error, "That prompt could not be saved.")}</Slip>
        )}
        {deletePreset.isError && (
          <Slip tone="stamp">{errorText(deletePreset.error, "That prompt could not be removed.")}</Slip>
        )}
        {test.isError && (
          <Slip tone="stamp">
            {errorText(test.error, "The test could not run. That is a problem reaching the model, not a problem with your prompt.")}
          </Slip>
        )}

        {storedWarnings.map((warning) => (
          <Slip key={warning} tone="pen">
            {warning}
          </Slip>
        ))}

        {result && <PreviewResult result={result} />}

        <div className="flex flex-wrap gap-tight">
          <Button
            variant="primary"
            busy={save.isPending}
            disabled={!dirty}
            onClick={() => save.mutate(draft, { onSuccess: () => setSaved(true) })}
          >
            Save
          </Button>
          {/* TESTING AN UNSAVED DRAFT is the only ordering that helps: the point
              is to find out before you commit to it. */}
          <Button
            busy={test.isPending}
            disabled={usingBuiltIn}
            onClick={() => {
              setResult(null);
              test.mutate(draft, { onSuccess: setResult });
            }}
          >
            {test.isPending ? "Testing…" : "Test on a sample job"}
          </Button>
          {/* THE REVERT, AND IT SHOWS NOTHING. Going back to the built-in rules
              is an EMPTY prompt, not a copy of ours pasted into the box — which
              is what keeps the default out of the browser and keeps a reverted
              account tracking our rulebook as it improves. */}
          <Button
            variant="ghost"
            disabled={usingBuiltIn}
            onClick={() => applyDraft("")}
          >
            Use built-in instructions
          </Button>
        </div>

        <SavePresetRow
          name={presetName}
          onName={setPresetName}
          busy={savePreset.isPending}
          disabled={usingBuiltIn || !presetName.trim() || atPresetCap}
          atCap={atPresetCap}
          overwrites={saveList.some((preset) => preset.name === presetName.trim())}
          onSave={() =>
            savePreset.mutate(
              { name: presetName.trim(), body: draft },
              { onSuccess: () => setPresetName("") },
            )
          }
        />
      </div>
    </Collapsible>
  );
}

function PresetBar({
  presets,
  activeBody,
  busyId,
  onApply,
  onDelete,
}: {
  presets: PromptPreset[];
  activeBody: string;
  busyId: number | null;
  onApply: (body: string) => void;
  onDelete: (id: number) => void;
}) {
  return (
    <div className="space-y-tight">
      <span className="caption">Saved prompts</span>
      <ul className="flex flex-wrap gap-tight">
        {presets.map((preset) => {
          const active = preset.body === activeBody;
          return (
            <li
              key={preset.id}
              className={`flex items-center gap-1.5 border px-2 py-1 text-meta ${
                active ? "border-pen bg-pen-soft text-pen" : "border-rule bg-field-2 text-ink-2"
              }`}
            >
              {/* Loading a preset only fills the editor. It is not saved until
                  the user presses Save, so trying one on costs nothing. */}
              <button
                type="button"
                className="max-w-50 truncate hover:underline"
                aria-pressed={active}
                onClick={() => onApply(preset.body)}
              >
                {preset.name}
              </button>
              <button
                type="button"
                aria-label={`Delete saved prompt ${preset.name}`}
                disabled={busyId === preset.id}
                className="text-ink-4 hover:text-stamp disabled:opacity-45"
                onClick={() => onDelete(preset.id)}
              >
                ×
              </button>
            </li>
          );
        })}
      </ul>
      <p className="text-meta text-ink-3">
        Loading one fills the editor. It only takes effect once you press Save.
      </p>
    </div>
  );
}

function SavePresetRow({
  name,
  onName,
  busy,
  disabled,
  atCap,
  overwrites,
  onSave,
}: {
  name: string;
  onName: (value: string) => void;
  busy: boolean;
  disabled: boolean;
  atCap: boolean;
  overwrites: boolean;
  onSave: () => void;
}) {
  return (
    <div className="space-y-tight border-t border-rule pt-3">
      <div className="flex flex-wrap items-end gap-tight">
        <label className="min-w-50 flex-1">
          <span className="caption">Save these instructions as</span>
          <input
            value={name}
            maxLength={80}
            placeholder="e.g. Career change, long form"
            onChange={(event) => onName(event.target.value)}
            className={`${controlClass} mt-1 h-10`}
          />
        </label>
        <Button busy={busy} disabled={disabled} onClick={onSave}>
          {overwrites ? "Overwrite" : "Save as"}
        </Button>
      </div>
      {overwrites && !atCap && (
        <p className="text-meta text-ink-3">That name already exists — saving replaces it.</p>
      )}
      {atCap && (
        <p className="text-meta text-stamp">
          You have the maximum number of saved prompts. Delete one, or reuse a name above.
        </p>
      )}
    </div>
  );
}

function PreviewResult({ result }: { result: PromptPreview }) {
  return (
    <div className="space-y-snug rounded-l border border-rule bg-field-2 px-4 py-3">
      <div className="flex flex-wrap items-baseline gap-tight">
        <Mark tone={TONE[result.status]}>{LABEL[result.status]}</Mark>
        <span className="max-w-prose text-meta text-ink-2">{result.summary}</span>
      </div>

      {result.problems.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-5 text-meta text-ink-3">
          {result.problems.map((problem) => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      )}

      {result.warnings.map((warning) => (
        <p key={warning} className="max-w-prose text-meta text-ink-3">
          {warning}
        </p>
      ))}

      {/* WHAT IT ACTUALLY WROTE, not just whether it parsed. A prompt can
          return perfect JSON and a terrible resume. */}
      {result.preview && (
        <div className="space-y-tight border-t border-rule pt-2.5 text-meta">
          <p className="text-ink-3">
            {result.preview.role_count} role{result.preview.role_count === 1 ? "" : "s"},{" "}
            {result.preview.bullet_count} bullets
            {result.preview.skill_groups.length > 0 &&
              `, skills grouped as ${result.preview.skill_groups.filter(Boolean).join(", ")}`}
          </p>
          {result.preview.summary && (
            <p className="max-w-prose text-ink-2">
              <span className="caption block">Summary it wrote</span>
              {result.preview.summary}
            </p>
          )}
          {result.preview.first_role && (
            <div className="max-w-prose text-ink-2">
              <span className="caption block">
                {result.preview.first_role.title}
                {result.preview.first_role.company && ` — ${result.preview.first_role.company}`}
              </span>
              <ul className="list-disc space-y-0.5 pl-5">
                {result.preview.first_role.bullets.map((bullet) => (
                  <li key={bullet}>{bullet}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
