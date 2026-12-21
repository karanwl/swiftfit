"use client";

import { useState } from "react";
import Link from "next/link";
import type { Route } from "next";
import { Button, Slip } from "@/components/ui/primitives";
import { Field, SelectField } from "@/components/ui/field";
import { Section, errorText } from "@/components/ui/layout";
import { CopyButton } from "@/components/ui/copy-button";
import { connectorCommand, connectorUrl, useOrigin } from "@/lib/connector";
import {
  type AiMode,
  type AiProvider,
  useAiSettings,
  useSaveAiSettings,
  useSetAiMode,
  useTestAiSettings,
} from "@/lib/ai-settings";

/** Choose who does SwiftFit's AI work: the person's own AI agent (no key), or a
 *  provider SwiftFit calls with their key or a local model. Used in Settings
 *  and as the first setup step. */
export function AiProviderSettings({ onSaved, bare = false }: { onSaved?: () => void; bare?: boolean }) {
  const settings = useAiSettings();
  const [view, setView] = useState<Exclude<AiMode, ""> | null>(null);

  if (settings.isPending) return <p className="text-meta text-ink-3">Loading…</p>;
  if (settings.isError || !settings.data) {
    return <Slip>{errorText(settings.error, "Could not load the AI settings.")}</Slip>;
  }
  const data = settings.data;
  const shown = view ?? (data.mode || (data.ready ? "provider" : "agent"));

  const body = (
    <div className="space-y-5">
      <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Who does the AI work">
        <ModeOption
          selected={shown === "agent"}
          onSelect={() => setView("agent")}
          title="My AI agent"
          detail="Claude, ChatGPT, Cursor or your own script does the writing. No API key needed."
        />
        <ModeOption
          selected={shown === "provider"}
          onSelect={() => setView("provider")}
          title="An AI provider"
          detail="SwiftFit writes resumes itself, with your own API key or a model on this computer."
        />
      </div>
      {shown === "agent" ? (
        <AgentModePanel active={data.mode === "agent"} providerReady={data.ready} onSaved={onSaved} />
      ) : (
        <ProviderForm onSaved={onSaved} />
      )}
    </div>
  );

  if (bare) return body;
  return (
    <Section
      title="Who does the AI work"
      description="SwiftFit stores your resume and applications, checks every resume and renders it. The writing comes from your agent or a provider you choose."
    >
      {body}
    </Section>
  );
}

function ModeOption({
  selected,
  onSelect,
  title,
  detail,
}: {
  selected: boolean;
  onSelect: () => void;
  title: string;
  detail: string;
}) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={selected}
      onClick={onSelect}
      className={`rounded-m border p-3 text-left transition-colors duration-(--duration-fast) ${
        selected ? "border-ink bg-field" : "border-rule hover:border-ink-3"
      }`}
    >
      <span className="block font-medium text-ink">{title}</span>
      <span className="mt-0.5 block text-meta text-ink-2">{detail}</span>
    </button>
  );
}

/** How to connect an agent, and the switch into agent mode. */
function AgentModePanel({
  active,
  providerReady,
  onSaved,
}: {
  active: boolean;
  providerReady: boolean;
  onSaved?: () => void;
}) {
  const origin = useOrigin();
  const setMode = useSetAiMode();
  const command = connectorCommand(origin);
  const mcp = connectorUrl(origin);
  const apiBase = `${origin.replace(/\/$/, "")}/api/v1`;

  return (
    <div className="space-y-4 text-meta">
      <ol className="list-decimal space-y-3 pl-5 text-ink-2">
        <li>
          <span className="text-ink">Claude Code:</span> run this in a terminal.
          <code className="mt-1 block break-all rounded-s bg-field px-2 py-1.5 font-mono text-micro text-ink">{command}</code>
          <CopyButton className="mt-1" size="sm" getText={() => command} label="Copy command" />
        </li>
        <li>
          <span className="text-ink">Claude Desktop, ChatGPT, Cursor and other MCP apps:</span> add a custom
          connector with the address <code className="font-mono text-micro text-ink">{mcp}</code>, then press Allow
          on the SwiftFit page that opens.
        </li>
        <li>
          <span className="text-ink">Any other agent or script:</span> create an API key under{" "}
          <Link href={"/settings#assistants" as Route} className="text-pen underline underline-offset-2">
            AI assistants
          </Link>{" "}
          and call <code className="font-mono text-micro text-ink">{apiBase}</code>. It serves the same tools, with
          definitions ready for function calling.
        </li>
      </ol>
      <p className="text-ink-2">Then ask your agent things like &ldquo;Add my resume to SwiftFit&rdquo; or &ldquo;Tailor my resume for this job&rdquo;.</p>
      {active ? (
        <p className="text-ink-2" role="status">
          {providerReady
            ? "Your agent can do the work. Your AI provider is also set up, so the Tailor button in this app uses it."
            : "Your agent does the AI work. The Tailor button will give you a request to paste into it."}
        </p>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            loading={setMode.isPending}
            onClick={() => setMode.mutate("agent", { onSuccess: () => onSaved?.() })}
          >
            Use my AI agent
          </Button>
          <span className="text-ink-3">You can add a provider later.</span>
        </div>
      )}
      {setMode.error && <Slip>{errorText(setMode.error, "Could not save.")}</Slip>}
    </div>
  );
}

/** A provider SwiftFit calls itself: a hosted one with the person's key, or a
 *  model on this computer. */
function ProviderForm({ onSaved }: { onSaved?: () => void }) {
  const settings = useAiSettings();
  const save = useSaveAiSettings();
  const test = useTestAiSettings();

  const data = settings.data!;
  const [picked, setPicked] = useState<string | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState<string | null>(null);
  const [fastModel, setFastModel] = useState<string | null>(null);
  const [strongModel, setStrongModel] = useState<string | null>(null);

  const providerId = picked ?? (data.choice.provider || data.active?.provider || data.providers[0]?.id || "");
  const provider = data.providers.find((p) => p.id === providerId) as AiProvider | undefined;
  const sameAsSaved = providerId === data.choice.provider;
  // Typed values win; otherwise what is saved for this provider; otherwise empty
  // (the placeholder shows the default the server would use).
  const fast = fastModel ?? (sameAsSaved ? data.choice.fast_model : "");
  const strong = strongModel ?? (sameAsSaved ? data.choice.strong_model : "");
  const url = baseUrl ?? (provider?.base_url || "");
  const needsModel = !provider?.default_models.strong;

  function choose(id: string) {
    setPicked(id);
    setApiKey("");
    setBaseUrl(null);
    setFastModel(null);
    setStrongModel(null);
    save.reset();
    test.reset();
  }

  function submit() {
    if (!provider) return;
    test.reset();
    save.mutate(
      {
        provider: provider.id,
        api_key: apiKey.trim() || undefined,
        base_url: provider.needs_base_url ? url.trim() : undefined,
        fast_model: fast.trim() || undefined,
        strong_model: strong.trim() || undefined,
      },
      {
        onSuccess: () => {
          setApiKey("");
          onSaved?.();
        },
      },
    );
  }

  const canSave =
    Boolean(provider) &&
    (!provider?.needs_key || provider.has_key || apiKey.trim().length > 0) &&
    (!provider?.needs_base_url || url.trim().length > 0) &&
    (!needsModel || strong.trim().length > 0 || fast.trim().length > 0);

  return (
    <div className="space-y-4">
      <p className={`text-meta ${data.ready ? "text-ink-2" : "text-ink-3"}`} role="status">
        {data.ready && data.active
          ? `In use: ${labelFor(data.providers, data.active.provider)}, ${data.active.strong_model} for writing resumes.`
          : "No AI provider is set up yet. Without one, your connected agent does the AI work."}
      </p>

      <SelectField label="Provider" value={providerId} onChange={(event) => choose(event.target.value)}>
        {data.providers.map((p) => (
          <option key={p.id} value={p.id}>
            {p.label}
            {p.has_key ? " (key saved)" : ""}
          </option>
        ))}
      </SelectField>

      {provider?.needs_key && (
        <Field
          label="API key"
          type="password"
          autoComplete="off"
          value={apiKey}
          onChange={(event) => setApiKey(event.target.value)}
          placeholder={provider.has_key ? "•••••••• saved. Leave blank to keep it" : "Paste your key"}
          hint={
            provider.key_url ? (
              <>
                Get one at{" "}
                <a className="underline" href={provider.key_url} target="_blank" rel="noreferrer">
                  {new URL(provider.key_url).host}
                </a>
                . It is stored encrypted on this computer and only sent to {provider.label}.
              </>
            ) : undefined
          }
        />
      )}

      {provider?.needs_base_url && (
        <Field
          label="Server address"
          value={url}
          onChange={(event) => setBaseUrl(event.target.value)}
          placeholder={data.local_base_url_hint}
          hint="Any OpenAI-compatible server. Ollama listens on http://localhost:11434/v1, LM Studio on http://localhost:1234/v1."
        />
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        <Field
          label={needsModel ? "Model" : "Model for writing (optional)"}
          value={strong}
          onChange={(event) => setStrongModel(event.target.value)}
          placeholder={provider?.default_models.strong || (provider?.id === "selfhost" ? "llama3.1:8b" : "model id")}
          hint="Used to tailor and revise resumes."
        />
        <Field
          label="Model for quick tasks (optional)"
          value={fast}
          onChange={(event) => setFastModel(event.target.value)}
          placeholder={provider?.default_models.fast || "same as above"}
          hint="Reading your resume and other small jobs."
        />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" size="sm" onClick={submit} disabled={!canSave} loading={save.isPending}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
        <Button size="sm" onClick={() => test.mutate()} disabled={!data.ready} loading={test.isPending}>
          {test.isPending ? "Checking…" : "Check it works"}
        </Button>
        {save.isSuccess && !test.data && <span className="text-meta text-ink-3">Saved.</span>}
      </div>
      {save.error && <Slip>{errorText(save.error, "Could not save.")}</Slip>}
      {test.data && (
        <Slip tone={test.data.ok ? "pass" : "stamp"}>
          {test.data.ok
            ? `Working: ${test.data.provider} answered with ${test.data.model}.`
            : `Not working yet: ${test.data.message}`}
        </Slip>
      )}
    </div>
  );

}

function labelFor(providers: AiProvider[], id: string): string {
  return providers.find((p) => p.id === id)?.label ?? id;
}
