"use client";

import Link from "next/link";
import type { Route } from "next";
import { CopyButton } from "@/components/ui/copy-button";
import { Button } from "@/components/ui/primitives";

/* WHAT TAILOR DOES WHEN SWIFTFIT HAS NO AI OF ITS OWN.
 *
 * The person's own agent does the writing, and SwiftFit cannot reach into the
 * agent to start it: MCP and the HTTP tool API are both the agent calling us.
 * So the button hands over the one sentence to say to the agent, with the job's
 * id in it so the agent tailors the right posting without asking. When the
 * agent starts, this row shows "Writing" like any other run. */

export function tailorRequest(jobs: { id: string; title?: string | null; company?: string | null }[]): string {
  const named = jobs.map((job) => {
    const what = [job.title, job.company].filter(Boolean).join(" at ");
    return what ? `${what} (job_id ${job.id})` : `job_id ${job.id}`;
  });
  return named.length === 1
    ? `Tailor my resume in SwiftFit for ${named[0]}.`
    : `Tailor my resume in SwiftFit for each of these jobs: ${named.join("; ")}.`;
}

export function AskYourAgent({ request, onClose }: { request: string; onClose: () => void }) {
  return (
    <div className="mt-1 w-full max-w-md rounded-m border border-rule bg-field p-3 text-meta" role="status">
      <p className="font-medium text-ink">Ask your AI agent to write it</p>
      <p className="mt-1 text-ink-2">
        SwiftFit has no AI of its own here, so your connected agent does the writing. Paste this into it:
      </p>
      <p className="mt-2 rounded-s bg-stock px-2 py-1.5 font-mono text-micro text-ink">{request}</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <CopyButton getText={() => request} label="Copy request" size="sm" variant="primary" />
        <Button size="sm" variant="ghost" onClick={onClose}>
          Close
        </Button>
        <Link href={"/settings#assistants" as Route} className="text-pen underline underline-offset-2">
          Connect an agent
        </Link>
      </div>
    </div>
  );
}
