"use client";

import { useEffect, useId, useState } from "react";
import { Button, Slip } from "@/components/ui/primitives";
import { controlClass } from "@/components/ui/field";
import { QuestionSequence } from "@/components/ui/question-sequence";
import { Skeleton, errorText } from "@/components/ui/layout";
import {
  evidenceHeadline,
  useApplyEvidence,
  useEvidenceQuestions,
  type EvidenceQuestion,
  type EvidenceResult,
  type EvidenceSurface,
} from "@/lib/resume-evidence";

/* THE EVIDENCE INTERVIEW, as a component both onboarding and Settings render.

   It asks, it does not lecture: each question is one bullet from the person's
   own resume, one question about it, and a box. Answering is optional per line
   and the whole thing is skippable — the point is to collect a few facts
   nobody but the candidate has, not to grade the resume in front of them.

   ONE LINE AT A TIME, through the same `QuestionSequence` the role questions
   use. These were cards stacked in a column, which made the count of them the
   first thing read and each question the third; a line you have already
   answered also had to stay on screen next to the one you are on. The
   questions are asked in sequence now, and the answers still go up together at
   the end — the API takes the whole set either way.

   THE CARD CHROME IS GONE WITH THE STACK, deliberately. It was a bordered
   `bg-field` box inside the setup panel, which is already a bordered `bg-field`
   box — and one of those per line, five deep, was the page structure. With one
   line on screen the panel is the container; a second box inside it was only
   ever there to separate the stack. */

interface Props {
  surface: EvidenceSurface;
  /** Called when the interview is over, whichever way — applied, skipped,
   *  nothing to ask, or a failure the person chose to move past. */
  onDone: (result: EvidenceResult | null) => void;
  /** Copy for the skip control. Onboarding says "Continue", Settings "Close". */
  skipLabel?: string;
}

export function EvidenceInterview({ surface, onDone, skipLabel = "Skip for now" }: Props) {
  const questions = useEvidenceQuestions();
  const apply = useApplyEvidence(surface);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [index, setIndex] = useState(0);

  // Ask once, on mount. A mutation rather than a query because the server
  // may run a document import first and always spends a model call — not
  // something a re-render or a cache refresh should repeat.
  useEffect(() => {
    questions.mutate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (apply.data) {
    return <Applied result={apply.data} onDone={() => onDone(apply.data ?? null)} />;
  }

  if (questions.isPending || questions.isIdle) {
    return (
      <div className="space-y-snug" aria-busy="true">
        <p className="text-meta text-ink-2">
          Reading your bullets for the ones a recruiter would skip past…
        </p>
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-20 w-full" />
        {/* An exit while it loads. This waits on a model call, and a step of
            onboarding that cannot be left until a provider answers is a step
            people close the tab on. */}
        <Button variant="ghost" size="sm" onClick={() => onDone(null)}>
          {skipLabel}
        </Button>
      </div>
    );
  }

  if (questions.error) {
    return (
      <div className="space-y-snug">
        <Slip>{errorText(questions.error, "Couldn't read the resume just now.")}</Slip>
        <Button variant="ghost" onClick={() => onDone(null)}>
          {skipLabel}
        </Button>
      </div>
    );
  }

  const list = questions.data?.questions ?? [];
  if (list.length === 0) {
    return (
      <div className="space-y-snug">
        <p className="text-meta text-ink-2">
          Every line on your resume already carries a number, a system or a result. Nothing
          to ask.
        </p>
        <Button variant="primary" onClick={() => onDone(null)}>
          Continue
        </Button>
      </div>
    );
  }

  const answered = list.filter((item) => (answers[item.id] ?? "").trim()).length;
  const census = questions.data;
  // Clamped, not trusted: the list arrives from a model call and a shorter one
  // must not index past its own end.
  const current = Math.min(index, list.length - 1);
  const item = list[current];
  if (!item) return null;

  return (
    <QuestionSequence
      noun="Question"
      total={list.length}
      index={current}
      onIndexChange={setIndex}
      note={
        answered === 0 ? "Answer any you can. Skip the rest." : `${answered} of ${list.length} answered.`
      }
      answered={answered}
      onSubmit={() =>
        apply.mutate(
          list
            .filter((entry) => (answers[entry.id] ?? "").trim())
            .map((entry) => ({
              ref: entry.ref,
              question: entry.question,
              answer: (answers[entry.id] ?? "").trim(),
            })),
        )
      }
      submitLabel={apply.isPending ? "Rewriting" : "Strengthen these lines"}
      submitBusy={apply.isPending}
      submitDisabled={answered === 0}
      finishEarlyLabel="Strengthen the lines I've answered"
      onSkipAll={() => onDone(null)}
      skipAllLabel={skipLabel}
    >
      {/* THE FRAMING BELONGS TO THE FIRST QUESTION. It explains what the whole
          interview is for, and repeating it above every line would be the page
          flow this replaced. */}
      {index === 0 && (
        <p className="mb-snug max-w-prose text-meta text-ink-2">
          {census && census.proof < census.bullets && (
            <>
              {census.proof} of {census.bullets} bullets state a number, a system or a result.{" "}
            </>
          )}
          These are the lines a recruiter would skim past. One fact each — a count, a before
          and after, the tool you did it in — and they get rewritten with what you say, and
          nothing you don&apos;t.
        </p>
      )}

      <QuestionBody
        item={item}
        value={answers[item.id] ?? ""}
        onChange={(value) => setAnswers((current) => ({ ...current, [item.id]: value }))}
      />

      {apply.error && (
        <div className="mt-snug">
          <Slip>{errorText(apply.error, "Couldn't rewrite the lines.")}</Slip>
        </div>
      )}
    </QuestionSequence>
  );
}

/* ONE LINE, AND THE QUESTION ABOUT IT. The line is the material and the
   question is the ask, so the ask is set in the display face at heading size
   and the line is quoted under it; the textarea is named by that heading rather
   than by a second visible label saying the same words twice. */
function QuestionBody({
  item,
  value,
  onChange,
}: {
  item: EvidenceQuestion;
  value: string;
  onChange: (value: string) => void;
}) {
  const questionId = useId();
  return (
    <div>
      {item.where && <p className="caption">{item.where}</p>}
      <blockquote className="mt-1 border-l-2 border-rule-strong pl-3 text-meta text-ink-2">
        {item.bullet}
      </blockquote>
      <h3
        id={questionId}
        data-question-heading
        tabIndex={-1}
        className="mt-4 font-display text-title font-semibold text-ink"
      >
        {item.question}
      </h3>
      <textarea
        aria-labelledby={questionId}
        rows={2}
        value={value}
        placeholder="In your own words. Leave it blank if you don't know."
        onChange={(event) => onChange(event.target.value)}
        className={`${controlClass} mt-2 py-2 leading-relaxed`}
      />
    </div>
  );
}

function Applied({ result, onDone }: { result: EvidenceResult; onDone: () => void }) {
  return (
    <div className="space-y-snug">
      <p className="text-meta font-medium text-ink">{evidenceHeadline(result)}</p>
      {result.applied.length > 0 && (
        <ul className="space-y-2">
          {result.applied.map((change) => (
            <li key={change.ref.join(".")} className="border border-rule bg-field p-3 text-meta">
              <p className="text-ink-3 line-through decoration-ink-4">{change.before}</p>
              <p className="mt-1 text-ink">{change.after}</p>
            </li>
          ))}
        </ul>
      )}
      <p className="max-w-prose text-meta text-ink-3">
        Saved to your resume. Every tailored resume from here on starts from these lines;
        you can edit any of them in Settings.
      </p>
      <Button variant="primary" onClick={onDone}>
        Continue
      </Button>
    </div>
  );
}
