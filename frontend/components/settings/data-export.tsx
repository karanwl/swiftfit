"use client";

import { useState } from "react";
import { apiBlob } from "@/lib/api";
import { downloadBlob } from "@/lib/download";
import { Section, errorText } from "@/components/ui/layout";
import { Button, Slip } from "@/components/ui/primitives";

/** The whole job search as one ZIP, built by the server and saved by the browser. */
export function DataExportSettings() {
  const [state, setState] = useState<"idle" | "preparing" | "saved">("idle");
  const [error, setError] = useState<unknown>(null);

  async function download() {
    setState("preparing");
    setError(null);
    try {
      const blob = await apiBlob("/api/workspace/export.zip");
      downloadBlob(blob, `swiftfit-export-${new Date().toISOString().slice(0, 10)}.zip`);
      setState("saved");
    } catch (err) {
      setError(err);
      setState("idle");
    }
  }

  return (
    <Section
      title="Download your data"
      description="Everything about your job search in one ZIP: a spreadsheet with one row per job, each job's description, the tailored resume (PDF, Word and text) and the base resume it was written from."
    >
      <div className="space-y-2">
        <p className="text-meta text-ink-2">
          Open <strong>jobs.csv</strong> first. For each job it shows which resume went with it, the job description it was
          written against, and whether your base resume has changed since. Passwords, API keys and sign-in tokens are never included.
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="secondary" size="sm" onClick={() => void download()} loading={state === "preparing"} disabled={state === "preparing"}>
            {state === "preparing" ? "Preparing" : "Download my data"}
          </Button>
          {state === "preparing" && <span className="text-micro text-ink-3">Large accounts can take a minute.</span>}
          {state === "saved" && <span className="text-micro text-ink-3">Saved to your downloads.</span>}
        </div>
        {error != null && <Slip>{errorText(error, "Could not prepare your download. Try again in a few minutes.")}</Slip>}
      </div>
    </Section>
  );
}
