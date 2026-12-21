"use client";

import { useEffect, useRef } from "react";
import Link from "next/link";
import type { Route } from "next";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { CopyButton } from "@/components/ui/copy-button";
import type { OnboardingStatus } from "@/lib/onboarding";

/* THE RESUME STEP WHEN SWIFTFIT HAS NO AI OF ITS OWN.
 *
 * Reading an uploaded file into a structured resume is model work, and here
 * the only model is the person's agent. So the step asks the agent to do it
 * (it reads the file and calls save_structured_resume) and watches for the
 * resume to arrive. Typing it into the editor is the no-AI-at-all route. */

const REQUEST = "Add my resume to SwiftFit. Here it is: ";

export function AgentResumeStep({ onDone, onSkip }: { onDone: () => void; onSkip: () => void }) {
  const status = useQuery({
    queryKey: ["onboarding"],
    queryFn: () => api<OnboardingStatus>("/api/workspace/onboarding"),
    refetchInterval: 3000,
  });
  const arrived = Boolean(status.data?.steps.find((step) => step.id === "resume")?.complete);

  // Once: the parent re-renders (and may pass a new `onDone`) while it moves on.
  const done = useRef(false);
  useEffect(() => {
    if (!arrived || done.current) return;
    done.current = true;
    onDone();
  }, [arrived, onDone]);

  return (
    <div className="space-y-4 text-meta">
      <p className="max-w-prose text-ink-2">
        Your AI agent reads your resume into SwiftFit. In your agent, attach your resume file (or paste its text)
        and say:
      </p>
      <p className="rounded-s bg-field px-3 py-2 font-mono text-micro text-ink">
        {REQUEST}
        <span className="text-ink-3">[your resume]</span>
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <CopyButton size="sm" variant="primary" getText={() => REQUEST} label="Copy request" />
        <Button size="sm" variant="ghost" onClick={onSkip}>
          Skip for now
        </Button>
      </div>
      <p className="text-ink-3" role="status" aria-live="polite">
        {arrived ? "Got it." : "Waiting for your agent… This page moves on by itself when your resume arrives."}
      </p>
      <p className="text-ink-3">
        No agent connected yet? See{" "}
        <Link href={"/settings#ai" as Route} className="text-pen underline underline-offset-2">
          Settings → AI
        </Link>
        . Or{" "}
        <Link href={"/resume-editor/edit" as Route} className="text-pen underline underline-offset-2">
          type it into the editor
        </Link>{" "}
        yourself.
      </p>
    </div>
  );
}
