"use client";

import Link from "next/link";
import { CopyButton } from "@/components/ui/copy-button";
import { connectorCommand, connectorDocs, connectorJson, connectorUrl, useOrigin } from "@/lib/connector";

// THE PATH FROM "I WANT THIS" TO "IT IS ADDED". One screen: the address with a
// copy button first, because the address is the whole thing that has to leave
// this page, then three steps, then the two other shapes a host may want.
//
// NO ASSISTANT IS NAMED ABOVE THE FOLD. The connector works with any host that
// takes a remote MCP server, and the steps are phrased so they hold for all of
// them. The command-line example is the one place a product name is
// unavoidable, because a command is not generic, and it is labelled as one.

const STEPS = [
  "Open your assistant's connector or tools settings.",
  "Add a custom connector and paste the address.",
  "Press Allow on the SwiftFit page that opens.",
];

function Snippet({ title, text, copyLabel }: { title: string; text: string; copyLabel: string }) {
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-meta font-semibold text-ink">{title}</h3>
        <CopyButton
          size="sm"
          variant="secondary"
          label={copyLabel}
          getText={() => text}
        />
      </div>
      <pre className="overflow-x-auto rounded-m border border-rule bg-field-2 p-3 text-micro leading-relaxed text-ink-2">
        <code>{text}</code>
      </pre>
    </div>
  );
}

export function ConnectGuide() {
  const origin = useOrigin();
  const url = connectorUrl(origin);
  return (
    <div className="min-h-dvh bg-stock text-ink">
      <header className="mx-auto flex h-topbar w-full max-w-3xl items-center gap-5 px-4 sm:px-6">
        <Link href="/" className="mr-auto font-display text-section font-bold">
          SwiftFit
        </Link>
        <Link href="/applications" className="hit-target hit-auto text-meta font-medium text-ink-3 hover:text-ink">
          Back to the app
        </Link>
      </header>

      <main id="main" className="mx-auto w-full max-w-3xl space-y-8 px-4 pt-6 pb-16 sm:px-6 sm:pt-12">
        <div>
          <h1 className="font-display text-title leading-tight font-semibold sm:text-display sm:leading-[1.05]">
            Connect SwiftFit to your assistant.
          </h1>
          <p className="mt-3 max-w-xl text-body text-ink-2">
            Paste this address into your assistant as a custom connector. It works while SwiftFit is
            running on this computer.
          </p>
        </div>

        <div className="rounded-l border border-rule bg-field p-4 sm:p-5">
          <label htmlFor="connector-url" className="caption">
            Connector address
          </label>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <input
              id="connector-url"
              readOnly
              value={url}
              onFocus={(event) => event.currentTarget.select()}
              className="measured h-11 min-w-0 flex-1 rounded-m border border-rule-strong bg-field-2 px-3 text-body text-ink"
            />
            <CopyButton
              variant="primary"
              label="Copy address"
              getText={() => url}
            />
          </div>
        </div>

        <ol className="grid gap-5 sm:grid-cols-3">
          {STEPS.map((step, index) => (
            <li key={step} className="flex flex-col gap-2 border-t-2 border-ink pt-3">
              <span className="measured text-meta text-ink-3">{index + 1}</span>
              <span className="text-body font-medium">{step}</span>
            </li>
          ))}
        </ol>

        <details className="group rounded-l border border-rule bg-field">
          <summary className="hit-target cursor-pointer list-none px-4 py-3 text-meta font-medium text-ink-2 hover:text-ink">
            Other ways to add it
          </summary>
          <div className="space-y-6 border-t border-rule p-4">
            <Snippet title="Config file" text={connectorJson(origin)} copyLabel="Copy config" />
            <Snippet title="Command line (example)" text={connectorCommand(origin)} copyLabel="Copy command" />
          </div>
        </details>

        <p className="text-meta text-ink-3">
          Disconnect any time in Settings.{" "}
          <a href={connectorDocs(origin)} className="text-pen underline underline-offset-2 hover:text-pen-strong">
            Full setup guide
          </a>
        </p>
      </main>
    </div>
  );
}
