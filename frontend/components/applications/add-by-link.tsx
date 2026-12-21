"use client";

import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/primitives";
import { Field, TextareaField } from "@/components/ui/field";
import { errorText } from "@/components/ui/layout";
import { RegisterFold } from "@/components/applications/register-controls";
import { FromScreens } from "@/components/applications/from-screens";


type LinkResult = {
  applications?: unknown[];
  known?: boolean;
  //: "corpus" | "fetched" | "manual" — where the text the resume is written
  //: against actually came from.
  description_source?: string;
  job?: { title?: string; company?: string } | null;
};


export function AddByLink() {
  const queryClient = useQueryClient();
  const [url, setUrl] = useState("");
  const [description, setDescription] = useState("");
  const [title, setTitle] = useState("");
  const [company, setCompany] = useState("");
  // THE LINK THE SERVER COULD NOT READ, not a boolean. A flag stayed true when
  // the user moved on to a different job, and the description they had typed
  // for the first posting was then sent as the description of the second one.
  // Keyed on the URL, the box belongs to the link that needed it.
  const [pasteFor, setPasteFor] = useState("");
  const [reason, setReason] = useState("");
  // The site that refused us, when one did. Indeed answers every server with
  // a 403 and says so in its robots.txt, so the ask changes: not "paste the
  // description" but "copy the page" — two keystrokes on the tab the user
  // already has open, and the server picks the posting out of the rest.
  const [closedSite, setClosedSite] = useState("");
  const [added, setAdded] = useState("");
  const [touch, setTouch] = useState(false);
  const [canPasteFromClipboard, setCanPasteFromClipboard] = useState(false);

  useEffect(() => {
    // Device facts, read after mount so the server render and the first
    // client render agree.
    setTouch(window.matchMedia?.("(hover: none) and (pointer: coarse)").matches ?? false);
    setCanPasteFromClipboard(typeof navigator !== "undefined" && Boolean(navigator.clipboard?.readText));
  }, []);

  const needsPaste = pasteFor !== "" && pasteFor === url.trim();
  // The box is open when the server asked for it for THIS link, or when words
  // arrived on their own and there is no link to key it on.
  const showBox = needsPaste || (url.trim() === "" && description.trim().length > 0);

  function finishAdding(data: LinkResult, tailored: boolean) {
    if (data?.applications) queryClient.setQueryData(["applications"], data);
    void queryClient.invalidateQueries({ queryKey: ["jobs"] });
    if (tailored) void queryClient.invalidateQueries({ queryKey: ["runs", "tailoring"] });
    setAdded(tailored ? confirmation(data) : savedConfirmation(data));
    setUrl("");
    setDescription("");
    setTitle("");
    setCompany("");
    setPasteFor("");
    setReason("");
    setClosedSite("");
  }

  function handleLinkError(error: unknown) {
    setAdded("");
    if (!canPaste(error)) return;
    setPasteFor(url.trim());
    setReason(refusalReason(error));
    const site = detailOf(error)?.site || "";
    setClosedSite(site);
  }

  const add = useMutation({
    mutationFn: () =>
      api<LinkResult>("/api/workspace/jobs/from-link", {
        method: "POST",
        body: {
          url: url.trim(),
          description: showBox ? description.trim() : "",
          title: title.trim(),
          company: company.trim(),
        },
      }),
    onSuccess: (data) => finishAdding(data, true),
    onError: handleLinkError,
  });

  const save = useMutation({
    mutationFn: () =>
      api<LinkResult>("/api/workspace/jobs/from-link/save", {
        method: "POST",
        body: {
          url: url.trim(), description: showBox ? description.trim() : "",
          title: title.trim(), company: company.trim(),
        },
      }),
    onSuccess: (data) => finishAdding(data, false),
    onError: handleLinkError,
  });
  const busy = add.isPending || save.isPending;
  const linkError = add.error || save.error;

  // WHETHER THIS SUBMIT CARRIES THE POSTING'S TEXT, which is a different
  // question from whether the box is on screen. The box is now also opened
  // SPECULATIVELY — when a reader came back with a link and no posting — and
  // until something is pasted into it that submit is still "go and read the
  // page", which takes visibly longer and says so on the button. Where the
  // server has already refused the link, the paste is the only way through and
  // the button says so before the text is long enough to enable it.
  const sendingText = needsPaste || description.trim().length >= 80;
  // A LINK IS ENOUGH UNLESS THE SERVER HAS ALREADY SAID IT IS NOT. Keyed on
  // `needsPaste` rather than on the box being visible, because the box is now
  // also opened speculatively — when a reader found no text — and in that case
  // the link has not been tried yet and deserves its attempt.
  const ready =
    (url.trim().length > 0 || description.trim().length >= 80) &&
    (!needsPaste || description.trim().length >= 80);
  // A saved link is useful even if its site refuses to give us a JD. Once the
  // person supplies its name, save without requiring a paragraph of text.
  const saveReady = Boolean(url.trim()) &&
    (ready || Boolean(title.trim() && company.trim()));

  return (
    <RegisterFold
      title="Add a job by link"
      // The promise the fold makes, and the one it now keeps: a link is enough,
      // because the server opens the posting. The description box is what
      // happens when that fails, not the normal way through.
      summary="Found one elsewhere? Paste the link — we read the posting."
    >
      <form
        className="space-y-2.5 border-t border-rule p-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (ready && !busy) {
            save.reset();
            add.mutate();
          }
        }}
      >
        <div className="flex items-end gap-2">
        <div className="min-w-0 flex-1">
        <Field
          label="Job link"
          type="url"
          inputMode="url"
          placeholder="https://…"
          value={url}
          onChange={(event) => {
            setUrl(event.target.value);
            setAdded("");
            // A description belongs to the posting it was copied from. Carrying
            // it over to a different link is how a resume gets written against
            // the wrong job.
            if (pasteFor && event.target.value.trim() !== pasteFor) {
              setPasteFor("");
              setDescription("");
              setReason("");
              setClosedSite("");
            }
          }}
          disabled={busy}
        />
        </div>
        {/* THE IPHONE'S ROUTE IN. Safari has no share target, so the path is
            copy the link in the other app, come here, and paste. One tap for
            that beats finding the field, long-pressing it, and choosing Paste
            from the bubble. The read itself is gated by the OS (iOS asks;
            Android needs the page focused), so a refusal is just a no-op. */}
        {touch && canPasteFromClipboard && (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={busy}
            onClick={async () => {
              let text = "";
              try {
                text = (await navigator.clipboard.readText()).trim();
              } catch {
                return;
              }
              if (!text) return;
              const link = /https?:\/\/[^\s<>"')\]]+/i.exec(text)?.[0];
              if (link && text.length - link.length < 80) {
                setUrl(link);
                setAdded("");
                return;
              }
              // Not a link: the posting's own text, copied off the page. It
              // needs a link to be filed under, so it goes in the box and the
              // link stays for the user.
              setDescription(text);
              if (url.trim()) setPasteFor(url.trim());
            }}
          >
            Paste
          </Button>
        )}
        </div>

        {showBox && (
          <>
            <TextareaField
              label={
                closedSite ? "The whole page" : "Job description"
              }
              rows={6}
              placeholder={
                closedSite
                  ? `Select everything on the ${closedSite} page, copy, and paste it here…`
                  : "Paste the posting text from the page…"
              }
              hint={
                closedSite
                  ? `${closedSite} doesn't let us open its pages, but you can: press ${selectAllKey()} on the posting, copy, and paste the lot. We'll pick the job out of the page.`
                  : "At least a paragraph or two — it is what the resume is written against."
              }
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              disabled={busy}
            />
            {/* Under the box, not instead of it: this fills the very same
                field, and a person who can copy the text should copy it — OCR
                is for a posting that will not let you select it. */}
            <FromScreens
              disabled={busy}
              onText={(text) => {
                setDescription(text);
                if (url.trim()) setPasteFor(url.trim());
              }}
            />
            {/* OPTIONAL, AND SAID SO. A posting we could not read has no name
                but the one the person looking at it gives it; leaving these
                blank is allowed and the server fills placeholders. Asking for
                them as required fields would put two more boxes between the
                user and the thing they came to do. */}
            <div className="grid gap-2.5 sm:grid-cols-2">
              <Field
                label={detailOf(linkError)?.needs_facts ? "Role title" : "Role title (optional)"}
                placeholder="Staff Engineer"
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                disabled={busy}
              />
              <Field
                label={detailOf(linkError)?.needs_facts ? "Company" : "Company (optional)"}
                placeholder="Example Inc"
                value={company}
                onChange={(event) => setCompany(event.target.value)}
                disabled={busy}
              />
            </div>
          </>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="submit"
            variant="primary"
            size="sm"
            disabled={!ready || busy}
            loading={add.isPending}
          >
            {add.isPending ? busyLabel(sendingText) : "Save and tailor"}
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={!saveReady || busy}
            loading={save.isPending}
            onClick={() => {
              add.reset();
              save.mutate();
            }}
          >
            {save.isPending ? (sendingText ? "Saving" : "Reading the posting") : "Save job"}
          </Button>
          {Boolean(linkError) && (
            <span className={showBox ? "text-micro text-ink-3" : "text-micro text-stamp"} role="alert">
              {detailOf(linkError)?.needs_facts
                ? "Enter the role title and hiring company below to save this link."
                : showBox && canPaste(linkError)
                ? closedSite
                  ? `${reason} — copy the page instead.`
                  : `${reason} — paste the description and we'll take it from there.`
                : errorText(linkError, "Could not save that job.")}
            </span>
          )}
          {/* The form empties on success, so without this the only evidence the
              button worked is a row further down a page the user may not be
              looking at. */}
          {added && !busy && !linkError && (
            <span className="text-micro text-ink-3" role="status">{added}</span>
          )}
        </div>
      </form>
    </RegisterFold>
  );
}


function busyLabel(needsPaste: boolean): string {
  // The two cases take visibly different amounts of time, and saying which one
  // is happening is the difference between a wait and a hang. A pasted
  // description goes straight to tailoring; a bare link means we are opening
  // the posting first.
  return needsPaste ? "Saving" : "Reading the posting";
}


function savedConfirmation(data: LinkResult | undefined): string {
  const role = (data?.job?.title || "").trim();
  const employer = (data?.job?.company || "").trim();
  const named = [role, employer].filter(Boolean).join(" at ") || "that job";
  return `Saved ${named}. Tailor it whenever you're ready.`;
}


function confirmation(data: LinkResult | undefined): string {
  const role = (data?.job?.title || "").trim();
  const employer = (data?.job?.company || "").trim();
  const named = [role, employer].filter(Boolean).join(" at ") || "that job";
  if (data?.known) return `Added ${named} — we already had this posting.`;
  if (data?.description_source === "fetched") return `Read the posting. Tailoring for ${named}.`;
  return `Tailoring for ${named}.`;
}


type LinkRefusal = { can_paste?: boolean; reason?: string; site?: string; needs_facts?: boolean };


function detailOf(error: unknown): LinkRefusal | undefined {
  const { status, data } = (error ?? {}) as {
    status?: number;
    data?: { detail?: LinkRefusal };
  };
  return status === 422 ? data?.detail : undefined;
}


function selectAllKey(): string {
  // "⌘A" to a Mac and "Ctrl+A" to everyone else: the one place this form
  // gives a keystroke, so it should be the right one.
  const mac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || "");
  return mac ? "⌘A" : "Ctrl+A";
}


function canPaste(error: unknown): boolean {
  return Boolean(detailOf(error)?.can_paste);
}


function refusalReason(error: unknown): string {
  // The server says WHY: a 404, a login wall, a page that paints its text in
  // JavaScript. "We couldn't read that page" alone reads as us being broken,
  // and a dead link deserves to be recognised as a dead link rather than
  // answered by the user copying out a posting that is gone.
  const reason = (detailOf(error)?.reason || "").trim();
  return reason ? `We couldn't read that page — ${reason}` : "We couldn't read that page";
}
