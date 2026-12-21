"use client";

import { STEP_COPY, STEP_ORDER, type OnboardingStatus, type StepId } from "@/lib/onboarding";
import { CheckIcon } from "@/components/ui/icons";















function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}

interface Props {
  status: OnboardingStatus | undefined;
  current: StepId;
  onSelect: (step: StepId) => void;
}



function reachable(status: OnboardingStatus | undefined, step: StepId, current: StepId): boolean {
  if (step === current) return true;
  const done = status?.steps.find((item) => item.id === step)?.complete;
  return Boolean(done) || status?.next_step === step;
}

export function ProgressRail({ status, current, onSelect }: Props) {
  const done = new Set(status?.steps.filter((step) => step.complete).map((step) => step.id));
  const currentIndex = STEP_ORDER.indexOf(current);

  return (
    <nav aria-label="Setup progress">
      {/* --- Phone: a bar and a count. A five-item vertical rail above the
          question would push the question itself below the fold, which is the
          one thing on the screen that has to be visible. */}
      <div className="lg:hidden">
        <div className="flex items-baseline justify-between gap-2">
          <p className="text-meta font-medium text-ink">{STEP_COPY[current].nav}</p>
          <p className="text-meta text-ink-3">
            Step {currentIndex + 1} of {STEP_ORDER.length}
          </p>
        </div>
        <div
          className="mt-2 flex gap-1"
          role="progressbar"
          aria-valuenow={currentIndex + 1}
          aria-valuemin={1}
          aria-valuemax={STEP_ORDER.length}
          aria-label={`Step ${currentIndex + 1} of ${STEP_ORDER.length}`}
        >
          {STEP_ORDER.map((step, index) => (
            <span
              key={step}
              className={cx(
                "h-1 flex-1 transition-colors duration-(--duration-base) ease-(--ease-out-quart)",
                done.has(step) || index <= currentIndex ? "bg-pen" : "bg-field-3",
              )}
            />
          ))}
        </div>
      </div>

      {/* --- Desktop: the full list, with the connecting line that makes it
          read as one sequence rather than five unrelated items. */}
      <ol className="hidden lg:block">
        {STEP_ORDER.map((step, index) => {
          const isDone = done.has(step);
          const isCurrent = step === current;
          const canGo = reachable(status, step, current);
          const last = index === STEP_ORDER.length - 1;
          return (
            <li key={step} className="relative flex gap-3 pb-1">
              {/* The rail itself. Drawn behind the markers and stopped short of
                  the last one so the sequence has an end. */}
              {!last && (
                <span
                  aria-hidden
                  className={cx(
                    "absolute top-6 bottom-0 left-[11px] w-px",
                    isDone ? "bg-pen-border" : "bg-rule",
                  )}
                />
              )}
              {/* A numbered box on a form, ticked when the field is filled.
                  The number is set in the machine's face so the column of them
                  aligns; a proportional digit at this size makes a five-item
                  rail look hand-drawn. */}
              <span
                aria-hidden
                className={cx(
                  "measured relative z-10 mt-1.5 grid size-[22px] shrink-0 place-items-center border text-[11px] font-medium",
                  "transition-colors duration-(--duration-fast) ease-(--ease-out-quart)",
                  isDone
                    ? "border-pen bg-pen text-field"
                    : isCurrent
                      ? "border-pen bg-pen-soft text-pen"
                      : "border-rule bg-field text-ink-4",
                )}
              >
                {isDone ? <CheckIcon size={13} /> : index + 1}
              </span>
              <button
                type="button"
                disabled={!canGo}
                onClick={() => onSelect(step)}
                aria-current={isCurrent ? "step" : undefined}
                // An explicit label rather than a visually-hidden span beside
                // the text: the accessible name would otherwise be built by
                // concatenating two nodes, and the separator between them is
                // trimmed away — "Resume— done" rather than "Resume — done".
                // The tick and the colour are the visual half of this; nothing
                // in the DOM says the state out loud without it.
                aria-label={`${STEP_COPY[step].nav}: ${
                  isDone ? "done" : isCurrent ? "current step" : "not started"
                }`}
                className={cx(
                  "hit-target hit-auto min-w-0 flex-1 px-2 py-2 text-left text-meta",
                  "transition-colors duration-(--duration-base) ease-(--ease-out-quart)",
                  isCurrent ? "font-medium text-ink" : "text-ink-3",
                  canGo && !isCurrent && "hover:bg-field-2 hover:text-ink",
                  !canGo && "cursor-not-allowed opacity-60",
                )}
              >
                {STEP_COPY[step].nav}
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
