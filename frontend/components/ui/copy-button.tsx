"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/primitives";

type Phase = "idle" | "working" | "copied" | "saved" | "failed";

/* PUTTING THE DOCUMENT WHERE THE APPLICATION FORM IS.
   Most applications end in a textarea, not an upload, and the only way to fill
   one used to be opening the PDF and drag-selecting it — which picks up the
   page furniture, loses the bullet marks, and on some viewers reorders the
   header.

   THE FALLBACK IS THE POINT, not a nicety. `navigator.clipboard` is absent on
   an insecure origin and throws when a browser decides the click was not a
   real gesture, and a button that only copies would then be a dead end. This
   one hands the same bytes to `onFallback` — a download — so replacing a
   download button with a copy button never removes the capability it replaced.
   The label says which of the two happened, because silently saving a file
   when somebody asked for a copy is worse than either. */
export function CopyButton({
  getText,
  label,
  copiedLabel = "Copied",
  savedLabel = "Saved instead",
  onFallback,
  onError,
  onDone,
  ...rest
}: {
  /** Resolved on click, not on render: the text may be a network round trip
   *  and nothing should fetch a resume nobody asked for. */
  getText: () => string | Promise<string>;
  label: string;
  copiedLabel?: string;
  savedLabel?: string;
  /** Given the text when the clipboard refuses it. Normally a download. */
  onFallback?: (text: string) => void;
  onError?: (message: string) => void;
  /** Fired once the resume has actually left the page, saying by which route.
   *  Telemetry: whether the fallback is a corner case or somebody's normal. */
  onDone?: (route: "clipboard" | "fallback") => void;
  // `onError` is omitted rather than renamed: the inherited one is the DOM
  // button's, which fires for a failed resource load and means nothing here.
} & Omit<React.ComponentProps<typeof Button>, "onClick" | "children" | "loading" | "onError">) {
  const [phase, setPhase] = useState<Phase>("idle");
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    if (phase === "idle" || phase === "working") return;
    const timer = window.setTimeout(() => alive.current && setPhase("idle"), 2500);
    return () => window.clearTimeout(timer);
  }, [phase]);

  async function run() {
    setPhase("working");
    let text: string;
    try {
      text = await getText();
    } catch (error) {
      if (!alive.current) return;
      setPhase("failed");
      onError?.(error instanceof Error ? error.message : "Could not read the resume.");
      return;
    }
    if (!text) {
      if (alive.current) setPhase("failed");
      onError?.("There is nothing to copy yet.");
      return;
    }
    // TESTED FOR, NOT OPTIONAL-CHAINED. On an insecure origin the property is
    // undefined rather than a throwing stub, and `await undefined` resolves —
    // so `await navigator.clipboard?.writeText(text)` takes the SUCCESS path
    // and reports "Copied" having copied nothing at all. The fallback exists
    // precisely for this browser and would never have run.
    const clipboard = navigator.clipboard;
    if (clipboard && typeof clipboard.writeText === "function") {
      try {
        await clipboard.writeText(text);
        onDone?.("clipboard");
        if (alive.current) setPhase("copied");
        return;
      } catch {
        // Refused: a browser that decided the click was not a real gesture,
        // or a permission policy. Falls through to the download.
      }
    }
    if (!alive.current) return;
    if (onFallback) {
      onFallback(text);
      onDone?.("fallback");
      setPhase("saved");
    } else {
      setPhase("failed");
      onError?.("This browser refused the clipboard.");
    }
  }

  const shown =
    phase === "copied" ? copiedLabel
      : phase === "saved" ? savedLabel
      : phase === "failed" ? "Could not copy"
      : label;

  return (
    <>
      <Button {...rest} loading={phase === "working"} onClick={() => void run()}>
        {shown}
      </Button>
      {/* The label change is the feedback for anybody watching the button, and
          nothing for somebody who is not. A live region says it once. */}
      <span role="status" aria-live="polite" className="sr-only">
        {phase === "copied" ? copiedLabel : phase === "saved" ? savedLabel : phase === "failed" ? "Could not copy" : ""}
      </span>
    </>
  );
}
