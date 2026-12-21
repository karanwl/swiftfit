"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "@/lib/api";
import { Section, SkeletonList, errorText } from "@/components/ui/layout";
import { Slip } from "@/components/ui/primitives";
import { CopyButton } from "@/components/ui/copy-button";
import { ConnectionRow, type Connection } from "./assistant-connection-row";

/* THE ASSISTANT CONNECTOR, from the account's side.
 *
 * Two things a person needs here and nowhere else: the address to paste into
 * Claude or ChatGPT to add SwiftFit, and a way to take access back from an
 * assistant they connected. The consent page promises the second, so this card
 * is the other half of that sentence.
 *
 * ABSENT, NOT BROKEN, ON A DEPLOYMENT WITHOUT THE CONNECTOR. The list answers
 * 404 there, and a card saying "could not load" would advertise a feature the
 * deployment does not serve. */

interface Connections {
  connections: Connection[];
  mcp_url: string;
  permissions: string[];
}

const KEY = ["assistant-connections"] as const;

export function ConnectedAssistantsSettings() {
  const queryClient = useQueryClient();
  const list = useQuery({
    queryKey: KEY,
    queryFn: () => api<Connections>("/api/connect/assistant/connections"),
    retry: false,
    staleTime: 30_000,
  });
  const disconnect = useMutation({
    mutationFn: (id: string) =>
      api(`/api/connect/assistant/connections/${encodeURIComponent(id)}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: KEY }),
  });

  if (list.isPending) return <SkeletonList rows={2} />;
  if (list.isError) {
    if (list.error instanceof ApiError && list.error.status === 404) return null;
    return <Section title="AI assistants"><Slip>{errorText(list.error, "Could not load connected assistants.")}</Slip></Section>;
  }
  const { connections, mcp_url: url, permissions } = list.data;
  const none = connections.length === 0;

  return (
    <Section
      title="AI assistants"
      description="Use SwiftFit from Claude, ChatGPT, or any assistant that supports connectors. Save a job link, tailor your resume and track applications from the chat."
    >
      {none ? <ConnectSteps url={url} /> : (
        <ul className="divide-y divide-rule border border-rule bg-field">
          {connections.map((connection) => (
            <ConnectionRow key={connection.id} connection={connection} available={permissions}
              onDisconnected={() => disconnect.mutate(connection.id)} disconnecting={disconnect.isPending} />
          ))}
        </ul>
      )}
      {none && <p className="text-meta text-ink-3">No assistants connected yet.</p>}
      {!none && (
        <details className="group border border-rule bg-field">
          <summary className="cursor-pointer list-none px-4 py-3 text-meta font-medium text-pen hover:text-pen-strong">
            Connect another assistant
          </summary>
          <div className="border-t border-rule"><ConnectSteps url={url} bare /></div>
        </details>
      )}
      {disconnect.error && <Slip>{errorText(disconnect.error, "Could not disconnect that assistant.")}</Slip>}
    </Section>
  );
}

/** How to add SwiftFit to an assistant: the address, then three steps. */
function ConnectSteps({ url, bare = false }: { url: string; bare?: boolean }) {
  const steps = [
    { head: "Copy the address", body: "Use the button above." },
    { head: "Add a custom connector", body: "In your assistant's settings, add a connector and paste the address." },
    { head: "Approve it", body: "Press Allow on the SwiftFit page that opens. You decide what it may do." },
  ];
  return (
    <div className={bare ? "bg-field" : "border border-rule bg-field"}>
      <div className="space-y-2 p-4">
        <p className="caption">Connector address</p>
        <div className="flex flex-wrap items-center gap-2">
          <code className="measured min-w-0 flex-1 break-all border border-rule bg-field-2 px-3 py-2 text-meta text-ink">{url}</code>
          <CopyButton getText={() => url} label="Copy" size="sm" variant="secondary" />
        </div>
      </div>
      <ol className="grid gap-px border-t border-rule bg-rule sm:grid-cols-3">
        {steps.map((step, index) => (
          <li key={step.head} className="flex gap-3 bg-field p-4">
            <span aria-hidden className="flex size-6 shrink-0 items-center justify-center rounded-full border border-ink text-micro font-semibold">{index + 1}</span>
            <div className="min-w-0">
              <p className="text-meta font-medium text-ink">{step.head}</p>
              <p className="mt-0.5 text-micro text-ink-3">{step.body}</p>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
