"use client";

import { useEffect, useRef, useState } from "react";
import { MAX_SHOTS, MAX_SHOT_BYTES, readScreens, type OcrProgress } from "@/lib/ocr";
import { Button } from "@/components/ui/primitives";

// THE ROUTE THAT WORKS INSIDE THE INDEED APP, and the only one that does.
//
// The app shares a link no server may open, allows no text selection, and is
// not a browser, so neither the clipper nor a copy reaches it. The screen is
// what is left: screenshot the posting, scrolling as needed, and hand the
// pictures over. `lib/ocr.ts` turns them back into the posting's text, in the
// browser, and from there it is an ordinary paste.
//
// NO SETUP AND NO SHARE TARGET, deliberately. A file input opens the photo
// picker on both phones, so this works on an iPhone with nothing installed
// and on Android without the PWA — the two-tap share-sheet routes are for
// people who add jobs often, and this is for everybody else.

export function FromScreens({
  onText,
  disabled,
}: {
  //: Handed the posting's text once the pictures have been read. The caller
  //: decides what that means — here it fills the description box it is
  //: rendered under.
  onText: (text: string) => void;
  disabled?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<OcrProgress | null>(null);
  const [error, setError] = useState("");
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const busy = progress !== null;

  return (
    <div className="space-y-1.5">
      <input
        ref={input}
        type="file"
        //: `capture` is deliberately absent: these are screenshots already in
        //: the camera roll, not photographs to be taken now.
        accept="image/png,image/jpeg,image/webp,image/heic,image/heif,image/*"
        multiple
        className="hidden"
        onChange={async (event) => {
          const picked = Array.from(event.target.files ?? []);
          // Cleared so picking the same screenshots twice still fires a change.
          event.target.value = "";
          if (!picked.length) return;
          setError("");
          const tooBig = picked.filter((file) => file.size > MAX_SHOT_BYTES);
          const shots = picked.filter((file) => file.size <= MAX_SHOT_BYTES).slice(0, MAX_SHOTS);
          if (!shots.length) {
            setError(
              tooBig.length
                ? "Those images are too large to read — a screenshot is usually well under a megabyte."
                : "Pick one or more screenshots of the posting.",
            );
            return;
          }
          setProgress({ shot: 1, shots: shots.length, ratio: 0 });
          try {
            const text = await readScreens(shots, (next) => {
              if (alive.current) setProgress(next);
            });
            if (!alive.current) return;
            if (text.trim().length < 80) {
              // A CLEAN VERDICT, NOT A HANG. The commonest cause is a picture
              // of the search results rather than the posting, and saying so
              // is more use than "nothing found".
              setError(
                "We couldn't find a job description in those. Screenshot the posting itself — the part under “Full job description”.",
              );
              return;
            }
            onText(text);
          } catch {
            if (alive.current) {
              setError("We couldn't read those images on this device. You can paste the text instead.");
            }
          } finally {
            if (alive.current) setProgress(null);
          }
        }}
      />
      <Button
        type="button"
        variant="secondary"
        size="sm"
        disabled={disabled}
        loading={busy}
        onClick={() => input.current?.click()}
      >
        {busy ? readingLabel(progress) : "Read from screenshots"}
      </Button>
      {!busy && !error && (
        <p className="text-micro text-ink-3">
          In the Indeed app: screenshot the posting (scroll and take two or three), then pick them
          here. We read the words off the pictures on your phone — they are never uploaded.
        </p>
      )}
      {busy && (
        <p className="text-micro text-ink-3">
          First time takes a moment — the reader downloads once, then it is instant.
        </p>
      )}
      {error && <p className="text-micro text-stamp">{error}</p>}
    </div>
  );
}


function readingLabel(progress: OcrProgress | null): string {
  if (!progress) return "Reading";
  // "Reading 2 of 3" is the only progress that means anything to somebody who
  // took three screenshots; a percentage within one image does not.
  return progress.shots > 1 ? `Reading ${progress.shot} of ${progress.shots}` : "Reading";
}
