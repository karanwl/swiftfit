"use client";

import { useState } from "react";
import { Button, Slip } from "@/components/ui/primitives";
import { Field, SelectField } from "@/components/ui/field";
import { Section, errorText } from "@/components/ui/layout";
import { type AiProvider, useAiSettings, useSaveAiSettings, useTestAiSettings } from "@/lib/ai-settings";

/** Choose where SwiftFit's AI runs: a hosted provider with your own key, or a
 *  model on this computer. Used in Settings and as the first setup step. */
export function AiProviderSettings({ onSaved, bare = false }: { onSaved?: () => void; bare?: boolean }) {
  const settings = useAiSettings();
  const save = useSaveAiSettings();
  const test = useTestAiSettings();

  const data = settings.data;
  const [picked, setPicked] = useState<string | null>(null);
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState<string | null>(null);
  const [fastModel, setFastModel] = useState<string | null>(null);
  const [strongModel, setStrongModel] = useState<string | null>(null);

  if (settings.isPending) return <p className="text-meta text-ink-3">Loading…</p>;
  if (settings.isError || !data) {
    return <Slip>{errorText(settings.error, "Could not load the AI settings.")}</Slip>;
  }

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

  const body = (
    <div className="space-y-4">
      <p className={`text-meta ${data.ready ? "text-ink-2" : "text-flag"}`} role="status">
        {data.ready && data.active
          ? `In use: ${labelFor(data.providers, data.active.provider)}, ${data.active.strong_model} for writing resumes.`
          : "No AI provider is set up yet. Tailoring and reading your resume need one."}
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

  if (bare) return body;
  return (
    <Section
      title="Where SwiftFit's AI runs"
      description="Your own key, or a model on this computer. Your resume is sent only to the provider you choose."
    >
      {body}
    </Section>
  );
}

function labelFor(providers: AiProvider[], id: string): string {
  return providers.find((p) => p.id === id)?.label ?? id;
}
