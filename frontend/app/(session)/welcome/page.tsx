"use client";

import { Suspense, useEffect, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import type { Route } from "next";
import Link from "next/link";
import { AuthGuard } from "@/components/auth-guard";
import { Slip, Button } from "@/components/ui/primitives";
import { Skeleton } from "@/components/ui/layout";
import { useResumeShape, type ResumeShape } from "@/lib/resume-shape";
import { ProgressRail } from "@/components/onboarding/progress-rail";
import { ResumeStep } from "@/components/onboarding/resume-step";
import { AgentResumeStep } from "@/components/onboarding/agent-resume-step";
import { agentDoesTheWork, useAiSettings } from "@/lib/ai-settings";
import { ResumeShapeStep } from "@/components/onboarding/resume-shape-step";
import { AiProviderSettings } from "@/components/settings/ai-provider";
import {
  STEP_COPY,
  STEP_ORDER,
  nextStepAfter,
  resolveStep,
  useOnboardingStatus,
  type StepId,
} from "@/lib/onboarding";

function WelcomeInner() {
  const router = useRouter();
  const params = useSearchParams();
  
  const status = useOnboardingStatus();
  const aiSettings = useAiSettings();
  const agentWrites = agentDoesTheWork(aiSettings.data);

  const step = resolveStep(status.data, params.get("step"));

  /* THE SHAPE IS EDITED LOCALLY AND SAVED ONCE.
     Its controls are worth trying against the page diagram before committing;
     an autosave per click would write six times and make Back mean nothing.
     Seeded from the server, so a reload restores what was chosen. */
  const shapeQuery = useResumeShape();
  const [shapeState, setShapeState] = useState<ResumeShape | null>(null);
  useEffect(() => {
    if (shapeQuery.data?.shape) setShapeState(shapeQuery.data.shape);
  }, [shapeQuery.data?.shape]);

  function goTo(next: StepId) {
    router.replace(`/welcome?step=${next}` as Route, { scroll: false });
  }

  function advance(from: StepId, outcome?: string) {
    // WHICH STEP LOSES PEOPLE. Every step leaves through here, so a step added
    // later is instrumented by existing. The step id is the whole payload.
    const done = status.data?.steps.filter((item) => item.complete).map((item) => item.id) ?? [];
    const next = nextStepAfter(from, done);
    if (next) {
      goTo(next);
      return;
    }
    finish();
  }

  function finish() {
    router.push("/applications" as Route);
  }

  const emailVerified = status.data?.email_verified !== false;
  const resumeDone = Boolean(status.data?.steps.find((item) => item.id === "resume")?.complete);

  return (
    <div className="min-h-dvh bg-stock">
      <header className="flex h-topbar items-center gap-3 px-4 sm:px-6">
        <span className="mr-auto font-display text-section font-semibold">SwiftFit</span>
        {/* A RETURNING ACCOUNT CAN LEAVE MID-STEP. A zero-progress account is
            the exception: that is a first run, and its exit is the front door. */}
        {(status.data?.complete || (status.data?.completed_count ?? 0) > 0) && (
          <Link href={"/applications" as Route}>
            <Button variant="ghost" size="sm">
              Back to the app
            </Button>
          </Link>
        )}
      </header>

      <main className="mx-auto w-full max-w-4xl px-4 pb-region sm:px-6">
        <div className="mx-auto max-w-prose py-section text-center">
          <h1 className="font-display text-title">Set up your resume</h1>
          <p className="mt-2 text-meta text-ink-2">
            {STEP_ORDER.length} short steps. Everything here can be changed later.
          </p>
        </div>

        <div className="grid gap-section lg:grid-cols-[13rem_1fr]">
          <div className="lg:sticky lg:top-6 lg:h-fit">
            <ProgressRail status={status.data} current={step} onSelect={goTo} />
          </div>

          <section className="min-w-0 border border-rule bg-field p-5 sm:p-6">
            <h2 className="font-display text-section">{STEP_COPY[step].title}</h2>
            {STEP_COPY[step].why && (
              <p className="mt-1 max-w-prose text-meta text-ink-2">{STEP_COPY[step].why}</p>
            )}

            <div className="mt-5">
              {status.isPending ? (
                <div className="space-y-snug">
                  <Skeleton className="h-24 w-full" />
                  <Skeleton className="h-9 w-32" />
                </div>
              ) : step === "ai" ? (
                <AiProviderSettings bare onSaved={() => advance("ai")} />
              ) : step === "resume" && !emailVerified ? (
                // The parse is the one step that spends a provider call, so it
                // is gated on a confirmed address, and says so before the upload.
                <div className="space-y-snug">
                  <Slip tone="flag">
                    Confirm your email address before uploading a resume. Reading it is the one
                    step that costs anything, so it waits for a confirmed address. Check your
                    inbox.
                  </Slip>
                  <Button onClick={() => advance("resume", "skip")}>Skip for now</Button>
                </div>
              ) : step === "resume" && agentWrites && !resumeDone ? (
                <AgentResumeStep
                  onDone={() => advance("resume", "upload")}
                  onSkip={() => advance("resume", "skip")}
                />
              ) : step === "resume" ? (
                <ResumeStep
                  onParsed={(_result, exit) => advance("resume", exit)}
                  onSkip={() => advance("resume", "skip")}
                  alreadyDone={resumeDone}
                />
              ) : shapeState && shapeQuery.data?.options ? (
                <ResumeShapeStep
                  shape={shapeState}
                  options={shapeQuery.data.options}
                  onChange={setShapeState}
                  onSaved={() => advance("resume_shape")}
                />
              ) : (
                <div className="space-y-snug">
                  <Skeleton className="h-24 w-full" />
                  <Skeleton className="h-9 w-32" />
                </div>
              )}
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}

export default function WelcomePage() {
  // `useSearchParams` needs a suspense boundary or the whole route opts out of
  // static rendering with a build-time warning.
  return (
    <AuthGuard>
      <Suspense fallback={<WelcomeFallback />}>
        <WelcomeInner />
      </Suspense>
    </AuthGuard>
  );
}

function WelcomeFallback() {
  return (
    <div className="mx-auto max-w-4xl space-y-snug px-4 py-region sm:px-6">
      <Skeleton className="h-8 w-64" />
      <Skeleton className="h-64 w-full" />
    </div>
  );
}
