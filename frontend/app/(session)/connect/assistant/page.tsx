"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useSession } from "@/lib/session";
import { Button, Slip } from "@/components/ui/primitives";
import { Skeleton, errorText } from "@/components/ui/layout";

// WHERE AN AI ASSISTANT IS APPROVED. Claude, ChatGPT or any MCP host that adds
// SwiftFit opens this page in a browser window, with `?request=` naming the
// authorization it started. The person sees which assistant is asking and
// where it will be sent back to, and approves. The backend answers the
// approval with the assistant's callback URL, carrying a one-use code.
//
// There is no sign-in: this server has one local user, and it only answers
// to this computer (see backend `app/core/local_guard.py`).

interface AssistantRequest {
  client_name: string;
  client_uri?: string;
  redirect_host: string;
}

const CAN_DO = [
  "Read and change your profile, resume and preferences",
  "Read, search, save and dismiss jobs",
  "Tailor, read and revise resumes and prompt presets",
  "Read applications and change their stages",
];

function requestPath(id: string, action = ""): string {
  return `/api/connect/assistant/requests/${encodeURIComponent(id)}${action ? `/${action}` : ""}`;
}

function Card({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-stock px-4 py-10">
      <section className="w-full max-w-md overflow-hidden rounded-l border border-rule bg-field">
        <div aria-hidden className="guilloche h-1.5 border-b border-rule" />
        <div className="space-y-5 px-6 pt-5 pb-6" aria-live="polite">
          {children}
        </div>
      </section>
    </div>
  );
}

function ConnectInner() {
  const requestId = useSearchParams().get("request") ?? "";
  const { user, loading } = useSession();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"" | "approve" | "deny">("");

  const request = useQuery({
    queryKey: ["assistant-request", requestId],
    queryFn: () => api<AssistantRequest>(requestPath(requestId)),
    enabled: Boolean(requestId),
    retry: false,
    staleTime: Infinity,
  });

  async function answer(action: "approve" | "deny") {
    setBusy(action);
    setError("");
    try {
      // THE BACKEND ANSWERS APPROVE ONLY TO A BEARER HEADER, never to the
      // cookie, on purpose: a cookie is attached by the browser to anything a
      // hostile page makes it send, and this click hands an assistant the
      // account. The browser no longer holds a readable token, so ask for one
      // with the cookie (a page elsewhere cannot read the answer), keep it in
      // this function, and send it on this one call. Without it the approval
      // was refused with a 401 and the assistant never received its code.
      // Denying hands nothing over, so it sends nothing.
      const headers: Record<string, string> = {};
      if (action === "approve") {
        const { token } = await api<{ token: string }>("/api/auth/extension-token", { method: "POST" });
        headers.Authorization = `Bearer ${token}`;
      }
      const result = await api<{ redirect_url: string }>(requestPath(requestId, action), { method: "POST", headers });
      // A full navigation, not the router: the destination is the assistant.
      window.location.assign(result.redirect_url);
    } catch (err) {
      setBusy("");
      setError(errorText(err, "Could not finish connecting. Start again from your assistant."));
    }
  }

  if (!requestId || request.isError) {
    return (
      <Card>
        <h1 className="font-display text-title">This link can&rsquo;t be used</h1>
        <Slip>
          {request.isError
            ? errorText(request.error, "This connection link is not valid.")
            : "This page is opened by your AI assistant when you connect SwiftFit to it."}
        </Slip>
        <p className="text-meta text-ink-2">
          Go back to your assistant and connect SwiftFit again. It will open a fresh link.
        </p>
      </Card>
    );
  }

  if (request.isPending || loading) {
    return (
      <Card>
        <Skeleton className="h-7 w-3/4" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-10 w-full" />
      </Card>
    );
  }

  const assistant = request.data.client_name;
  const host = request.data.redirect_host;

  if (busy === "approve") {
    return (
      <Card>
        <h1 className="font-display text-title">Connecting {assistant}&hellip;</h1>
        <p className="text-meta text-ink-2">Taking you back to {host || "your assistant"}.</p>
      </Card>
    );
  }

  return (
    <Card>
      <div>
        <p className="text-micro uppercase tracking-wide text-ink-3">Connect an assistant</p>
        <h1 className="mt-1 font-display text-title">
          {user ? `Let ${assistant} use SwiftFit?` : `Connect ${assistant} to SwiftFit`}
        </h1>
        <p className="mt-1.5 text-meta text-ink-2">
          {user
            ? "It will work on your SwiftFit data from the chat, the same as you would in the app."
            : "SwiftFit isn't responding. Make sure it is running, then try again."}
        </p>
      </div>

      {user ? (
        <>
          <div className="border border-rule bg-field-2 px-4 py-3">
            <p className="text-meta text-ink-2">{assistant} will be able to:</p>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-meta text-ink">
              {CAN_DO.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </div>
          <p className="text-micro text-ink-3">
            {host ? <>You&rsquo;ll be sent back to <span className="measured text-ink-2">{host}</span>.</> : null}{" "}
            Change what this assistant can do or disconnect it in Settings at any time.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" size="sm" disabled={Boolean(busy)} onClick={() => void answer("approve")}>
              Allow
            </Button>
            <Button variant="secondary" size="sm" disabled={Boolean(busy)} onClick={() => void answer("deny")}>
              Cancel
            </Button>
          </div>
        </>
      ) : (
        <>
          <Button variant="ghost" size="sm" disabled={Boolean(busy)} onClick={() => void answer("deny")}>
            Cancel
          </Button>
        </>
      )}

      {error && <Slip>{error}</Slip>}
    </Card>
  );
}

export default function ConnectAssistantPage() {
  return (
    <Suspense fallback={null}>
      <ConnectInner />
    </Suspense>
  );
}
