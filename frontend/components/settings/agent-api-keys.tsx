"use client";

import { useState } from "react";
import { Button, Slip } from "@/components/ui/primitives";
import { Field } from "@/components/ui/field";
import { Section, SkeletonList, errorText } from "@/components/ui/layout";
import { CopyButton } from "@/components/ui/copy-button";
import { useOrigin } from "@/lib/connector";
import {
  type CreatedAgentApiKey,
  useAgentApiKeys,
  useCreateAgentApiKey,
  useRevokeAgentApiKey,
} from "@/lib/agent-api-keys";

/* API KEYS FOR AGENTS THAT DO NOT SPEAK MCP.
 *
 * The other half of "AI assistants": MCP hosts connect with the address and an
 * Allow click; a script or a function-calling agent needs a key instead. Same
 * tools either way (`/api/v1/tools` is the MCP tool list). The key is shown
 * once, right after it is made, because only its hash is kept. */

export function AgentApiKeysSettings() {
  const origin = useOrigin();
  const keys = useAgentApiKeys();
  const create = useCreateAgentApiKey();
  const revoke = useRevokeAgentApiKey();
  const [name, setName] = useState("");
  const [fresh, setFresh] = useState<CreatedAgentApiKey | null>(null);

  const base = `${origin.replace(/\/$/, "")}/api/v1`;
  const example = [
    `curl ${base}/tools?format=openai`,
    `curl -X POST ${base}/tools/get_account \\`,
    `  -H "Authorization: Bearer ${fresh?.key ?? "sfk_…"}" -H "Content-Type: application/json" -d '{}'`,
  ].join("\n");

  function submit() {
    const trimmed = name.trim();
    if (!trimmed) return;
    create.mutate(trimmed, {
      onSuccess: (created) => {
        setFresh(created);
        setName("");
      },
    });
  }

  return (
    <Section
      title="API keys"
      description="For agents and scripts that don't use MCP, such as an OpenAI or LangChain agent, n8n, or your own code. A key can do everything the connector can."
    >
      <div className="space-y-4 text-meta">
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          <div className="min-w-[14rem] flex-1">
            <Field
              label="Name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="e.g. my job-hunt script"
              maxLength={120}
            />
          </div>
          <Button type="submit" size="sm" variant="primary" disabled={!name.trim()} loading={create.isPending}>
            Create key
          </Button>
        </form>
        {create.error && <Slip>{errorText(create.error, "Could not create the key.")}</Slip>}

        {fresh && (
          <div className="rounded-m border border-ink bg-field p-3" role="status">
            <p className="font-medium text-ink">Copy your key now. It won&rsquo;t be shown again.</p>
            <code className="mt-2 block break-all rounded-s bg-stock px-2 py-1.5 font-mono text-micro text-ink">
              {fresh.key}
            </code>
            <div className="mt-2 flex gap-2">
              <CopyButton size="sm" variant="primary" getText={() => fresh.key} label="Copy key" />
              <Button size="sm" variant="ghost" onClick={() => setFresh(null)}>
                Done
              </Button>
            </div>
          </div>
        )}

        {keys.isPending ? (
          <SkeletonList rows={1} />
        ) : keys.isError ? (
          <Slip>{errorText(keys.error, "Could not load your keys.")}</Slip>
        ) : keys.data.keys.length === 0 ? (
          <p className="text-ink-3">No keys yet.</p>
        ) : (
          <ul className="divide-y divide-rule border-y border-rule">
            {keys.data.keys.map((key) => (
              <li key={key.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
                <span className="font-medium text-ink">{key.name}</span>
                <code className="font-mono text-micro text-ink-3">{key.prefix}…</code>
                <span className="text-micro text-ink-3">
                  {key.last_used_at ? `Last used ${new Date(key.last_used_at).toLocaleString()}` : "Never used"}
                </span>
                <span className="flex-1" />
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => revoke.mutate(key.id)}
                  disabled={revoke.isPending}
                  aria-label={`Revoke ${key.name}`}
                >
                  Revoke
                </Button>
              </li>
            ))}
          </ul>
        )}

        <details className="text-ink-2">
          <summary className="cursor-pointer text-ink">How an agent uses a key</summary>
          <ol className="mt-2 list-decimal space-y-1 pl-5">
            <li>
              Give your model the instructions at <code className="font-mono text-micro">{base}/instructions</code>.
            </li>
            <li>
              Give it the tools from <code className="font-mono text-micro">{base}/tools?format=openai</code> (or{" "}
              <code className="font-mono text-micro">format=anthropic</code>).
            </li>
            <li>
              When it calls a tool, send the arguments to{" "}
              <code className="font-mono text-micro">POST {base}/tools/&lt;name&gt;</code> with the key.
            </li>
          </ol>
          <pre className="mt-2 overflow-x-auto rounded-s bg-field px-2 py-1.5 font-mono text-micro text-ink">{example}</pre>
        </details>
      </div>
    </Section>
  );
}
