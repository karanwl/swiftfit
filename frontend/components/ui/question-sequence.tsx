"use client";

import { useEffect, useRef, type ReactNode } from "react";
import { Button } from "@/components/ui/primitives";

/* ONE QUESTION AT A TIME.

   Both of this product's question flows used to render every question at once
   — the role questions as a stack of fieldsets with a single Continue, the
   resume evidence interview as a stack of cards with a single "Strengthen
   these lines". That reads as a form to be filled in, and the two things it
   costs are the two that matter most in setup: the first question is buried
   under an unknown number of others, and nothing tells you how much is left.

   So the questions are asked in sequence, and this is the shell both flows
   share. It owns the three pieces that have to behave identically for the
   sequence to feel like one interaction:

     * WHERE YOU ARE — a count and a segmented bar, the same idiom the setup
       rail already uses for its steps (see progress-rail.tsx). Reusing it is
       the point: a five-question interview inside step three should not invent
       a second progress language.
     * HOW YOU MOVE — Back, and one primary control that reads "Next" until the
       last question, where it becomes the flow's own verb. Next is NEVER
       disabled: advancing without answering is how you skip a question, which
       is what the copy next to it has always promised.
     * HOW YOU LEAVE — a finish-early control the moment anything is answered
       (a sequence must not force four extra clicks to submit one answer), and
       the flow's own always-available skip.

   NO COUNTER FOR A SINGLE QUESTION. The point is to disclose a sequence, and
   there is no sequence to disclose; `total === 1` renders the question and its
   action with none of this chrome.

   FOCUS GOES TO THE QUESTION. Swapping the body under a control the user just
   pressed leaves a keyboard or screen-reader user on a button whose label has
   changed under them and no announcement of what arrived, so the flow's own
   heading is focused on every change. The flow marks that heading with
   `data-question-heading` and gives it `tabIndex={-1}`; naming a wrapper
   instead would be simpler and wrong, because the question would then be in the
   accessibility tree twice — once as the group's name and again as the text of
   the heading inside it — and a screen reader would read it out double on every
   step. The focus test in each flow's suite holds the marker in place. */

function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}

interface Props {
  /** What one item is called, for the counter: "Question". */
  noun: string;
  total: number;
  index: number;
  onIndexChange: (next: number) => void;
  /** The flow's own sentence about progress, e.g. "2 of 4 answered." */
  note?: string;
  /** How many items are answered so far, for the finish-early control. */
  answered?: number;
  /** Submit every answer given so far. */
  onSubmit: () => void;
  submitLabel: string;
  submitBusy?: boolean;
  submitDisabled?: boolean;
  /** Offered once an answer exists and the last question is not on screen. */
  finishEarlyLabel?: string;
  /** Leave the whole flow without submitting. */
  onSkipAll: () => void;
  skipAllLabel: string;
  children: ReactNode;
}

export function QuestionSequence({
  noun,
  total,
  index,
  onIndexChange,
  note,
  answered = 0,
  onSubmit,
  submitLabel,
  submitBusy = false,
  submitDisabled = false,
  finishEarlyLabel,
  onSkipAll,
  skipAllLabel,
  children,
}: Props) {
  const sequenced = total > 1;
  const last = index >= total - 1;
  const body = useRef<HTMLDivElement>(null);
  const seen = useRef<number | null>(null);

  /* FOCUS FOLLOWS THE QUESTION.

     NOT ON THE FIRST RENDER, deliberately: nothing has changed yet, and seizing
     focus on mount is how a page fights the browser. Only a change moves it.

     `seen` HOLDS THE INDEX RATHER THAN A "HAVE I RUN YET" FLAG, and that is not
     tidiness — under `reactStrictMode` React runs mount effects twice, so a
     boolean is set by the first run and read as "mounted, therefore this is a
     change" by the second. The symptom was the heading carrying the focus ring
     the instant /welcome opened, in dev only, which is exactly the kind of
     defect that ships because production looks fine. */
  useEffect(() => {
    if (!sequenced) return;
    const previous = seen.current;
    seen.current = index;
    if (previous === null || previous === index) return;
    body.current?.querySelector<HTMLElement>("[data-question-heading]")?.focus();
  }, [index, sequenced]);

  return (
    <div className="space-y-snug">
      {sequenced && (
        <div>
          <div className="flex items-baseline justify-between gap-2">
            <p className="text-meta text-ink-3">
              {noun} {index + 1} of {total}
            </p>
            {note && <p className="text-meta text-ink-3">{note}</p>}
          </div>
          <div
            className="mt-2 flex gap-1"
            role="progressbar"
            aria-valuenow={index + 1}
            aria-valuemin={1}
            aria-valuemax={total}
            aria-label={`${noun} ${index + 1} of ${total}`}
          >
            {Array.from({ length: total }, (_, step) => (
              <span
                key={step}
                className={cx(
                  "h-1 flex-1 transition-colors duration-(--duration-base) ease-(--ease-out-quart)",
                  step <= index ? "bg-pen" : "bg-field-3",
                )}
              />
            ))}
          </div>
        </div>
      )}

      {/* Keyed on the index so the arrival replays for each question. The
          global `prefers-reduced-motion` rule in globals.css collapses it to
          1ms, so this needs no query of its own. */}
      <div key={index} ref={body} className="question-in">
        {children}
      </div>

      <div className="flex flex-wrap items-center gap-snug">
        <Button
          variant="primary"
          loading={last ? submitBusy : false}
          disabled={last ? submitDisabled : false}
          onClick={last ? onSubmit : () => onIndexChange(index + 1)}
        >
          {last ? submitLabel : "Next"}
        </Button>
        {sequenced && index > 0 && (
          <Button variant="ghost" onClick={() => onIndexChange(index - 1)}>
            Back
          </Button>
        )}
        {note && !sequenced && <p className="text-meta text-ink-3">{note}</p>}
      </div>

      <p className="flex flex-wrap items-center gap-x-snug gap-y-1 text-meta text-ink-4">
        {sequenced && !last && answered > 0 && finishEarlyLabel && (
          <button
            type="button"
            onClick={onSubmit}
            className="hit-target hit-auto underline underline-offset-2 hover:text-ink"
          >
            {finishEarlyLabel}
          </button>
        )}
        <button
          type="button"
          onClick={onSkipAll}
          className="hit-target hit-auto underline underline-offset-2 hover:text-ink"
        >
          {skipAllLabel}
        </button>
      </p>
    </div>
  );
}
