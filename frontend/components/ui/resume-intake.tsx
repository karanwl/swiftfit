"use client";

import { useRef, useState, type ReactNode } from "react";
import { Slip, Button } from "@/components/ui/primitives";
import { TextareaField } from "@/components/ui/field";
import { errorText } from "@/components/ui/layout";
import { DownloadIcon, UploadIcon } from "@/components/ui/icons";


















const ACCEPT = ".pdf,.docx,.txt";
const ACCEPT_MIME = [
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "text/plain",
].join(",");




const MIN_PASTE_CHARS = 80;

/**
 * THE LARGEST FILE THIS DEPLOY CAN CARRY, AND IT IS THE HOST'S NUMBER.
 * Every upload goes through the /api proxy, which on Vercel is a function
 * whose request body is capped at 4.5 MB (multipart framing included). Past
 * that, Vercel answers 413 itself and the person sees a platform error page
 * instead of a sentence. The backend would accept 5 MB; 4 MB leaves room for
 * the multipart overhead, and real resumes are tens to hundreds of KB.
 */
export const MAX_UPLOAD_BYTES = 4 * 1024 * 1024;

export interface ResumeIntakeProps {

  onSubmit: (input: File | string) => void;
  pending: boolean;
  error?: unknown;

  submitLabel?: string;



  pendingNote?: ReactNode;


  footer?: ReactNode;
  errorFallback?: string;








  fileOnly?: boolean;
}

export function ResumeIntake({
  onSubmit,
  pending,
  error,
  submitLabel = "Choose a file",
  pendingNote,
  footer,
  errorFallback = "Could not read that resume.",
  fileOnly = false,
}: ResumeIntakeProps) {
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [pasting, setPasting] = useState(false);
  const [pasted, setPasted] = useState("");
  const [fileName, setFileName] = useState("");
  const [tooLarge, setTooLarge] = useState("");

  function submit(value: File | string) {
    // GUARDED HERE, NOT AT EACH CALL SITE. Both buttons are `Button`s, which
    // disable themselves while `loading` — but a DROP is not a button, and
    // dragging a second file onto the zone during a parse fired a second one.
    // On the free tool that spends two of a visitor's three hourly parses and
    // races two `begin()` calls to decide which resume they end up editing.
    if (pending) return;
    if (value instanceof File && value.size > MAX_UPLOAD_BYTES) {
      setTooLarge(
        `${value.name} is ${(value.size / (1024 * 1024)).toFixed(1)} MB; the limit is ` +
          `${MAX_UPLOAD_BYTES / (1024 * 1024)} MB. Export a smaller PDF, or paste the text instead.`,
      );
      return;
    }
    setTooLarge("");
    if (value instanceof File) setFileName(value.name);
    onSubmit(value);
  }

  return (
    <div className="space-y-snug">
      {!pasting && (
        <div
          onDragOver={(event) => {
            event.preventDefault();
            if (!pending) setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            const file = event.dataTransfer.files?.[0];
            if (file) submit(file);
          }}
          className={
            " border border-dashed px-6 py-10 text-center " +
            "transition-colors duration-(--duration-base) ease-(--ease-out-quart) " +
            (dragging
              ? "border-pen bg-pen-soft"
              : "border-rule-strong bg-field-2 hover:border-pen-border")
          }
        >
          <input
            ref={input}
            type="file"
            accept={`${ACCEPT},${ACCEPT_MIME}`}
            className="sr-only"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) submit(file);
              event.target.value = "";
            }}
          />
          <span className="mx-auto grid size-11 place-items-center bg-field-3 text-ink-3">
            {dragging ? <DownloadIcon size={20} /> : <UploadIcon size={20} />}
          </span>
          <p className="mt-2 font-display text-section">
            {dragging ? "Drop it here" : "Drag your resume here"}
          </p>
          <p className="mt-1 text-meta text-ink-3">PDF, DOCX or TXT.</p>
          <div className="mt-4 flex flex-wrap justify-center gap-tight">
            <Button variant="primary" onClick={() => input.current?.click()} loading={pending}>
              {pending ? `Reading ${fileName || "resume"}` : submitLabel}
            </Button>
            {!fileOnly && (
              <Button variant="ghost" onClick={() => setPasting(true)} disabled={pending}>
                Paste the text instead
              </Button>
            )}
          </div>
        </div>
      )}

      {pasting && (
        <div className="space-y-snug">
          <TextareaField
            label="Resume text"
            rows={12}
            value={pasted}
            onChange={(event) => setPasted(event.target.value)}
            placeholder="Paste the whole thing: roles, dates, bullet points and all."
            hint="Formatting doesn't matter. Everything is read as plain text."
          />
          <div className="flex flex-wrap gap-tight">
            <Button
              variant="primary"
              onClick={() => submit(pasted)}
              loading={pending}
              disabled={pasted.trim().length < MIN_PASTE_CHARS}
            >
              Use this resume
            </Button>
            <Button variant="ghost" onClick={() => setPasting(false)} disabled={pending}>
              Upload a file instead
            </Button>
          </div>
        </div>
      )}

      {pending && pendingNote && <Slip tone="pen">{pendingNote}</Slip>}
      {tooLarge && <Slip>{tooLarge}</Slip>}
      {error != null && !tooLarge && <Slip>{errorText(error, errorFallback)}</Slip>}
      {footer}
    </div>
  );
}
