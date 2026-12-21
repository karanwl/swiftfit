// The longest posting text the server accepts from a paste.
const CLIP_MAX_DESCRIPTION = 60_000;

// READING A POSTING OFF A SCREENSHOT, IN THE BROWSER.
//
// WHY THIS EXISTS. Indeed's own app is the one place none of the other routes
// reach: it shares a link no server may open (`link_read._CLOSED_TO_SERVERS`,
// and measured 2026-09-12 to answer a residential phone the same way), it
// allows no text selection, and it is not a browser, so the clipper cannot
// run in it. What it cannot withhold is the screen. A screenshot is the one
// artefact a person can always produce, and this turns it back into text.
//
// WHY IN THE BROWSER AND NOT ON THE SERVER. The engine and its language data
// are ~5.9MB on disk served from our own origin (~3.2MB over the wire, the
// core being gzipped in transit and the language data already compressed) (`public/tesseract`), cached by the
// browser after the first job, and then every screenshot after that costs
// nothing and needs no network. The alternative was a vision model per
// screenshot, which is a per-use cost and a new capability in the LLM layer
// for a job crisp rendered text does not need — measured 2026-09-12 on
// phone-sized renders of a job page: 100% word recall at 585-700ms a
// screenshot, at every device pixel ratio from 1x to 3x.
//
// THE CDN IS NOT AN OPTION HERE: `next.config.ts` allows scripts only from
// our origin and two Google hosts, so the worker, the core and the language
// data are all served from `public/`. `corePath` names the SIMD build
// EXPLICITLY rather than letting the library guess and 404 — every browser
// since Safari 16.4 has wasm SIMD, and a clean failure is better than a
// mystery fetch.

// ABSOLUTE, AND THAT IS NOT A STYLE CHOICE. tesseract.js runs its worker from
// a `blob:` URL, and a blob has no base to resolve a relative path against:
// with "/tesseract" the core's own XHR for the language data fails with
// "Invalid URL" and the worker aborts mid-init, which looks exactly like a
// hang (measured 2026-09-12 in Chromium). Built at call time because this
// module is imported into a server render too.
function base(): string {
  return `${window.location.origin}/tesseract`;
}

//: A screenshot is one screenful, so a posting is two or three of them. More
//: than this is not a posting; it is somebody's camera roll.
export const MAX_SHOTS = 8;

//: Bigger than any screenshot a phone takes, and small enough that a person
//: who picked a photo by accident is told so instead of waiting.
export const MAX_SHOT_BYTES = 12 * 1024 * 1024;

export type OcrProgress = {
  //: 1-based, for "Reading 2 of 3".
  shot: number;
  shots: number;
  //: 0..1 within the current shot.
  ratio: number;
};

type Worker = {
  recognize: (image: Blob) => Promise<{ data: { text: string; confidence: number } }>;
  terminate: () => Promise<unknown>;
};

let pending: Promise<Worker> | null = null;
let progress: ((ratio: number) => void) | undefined;

async function worker(onProgress?: (ratio: number) => void): Promise<Worker> {
  // ONE WORKER, KEPT. Starting it costs the wasm compile and the language
  // load; a person adding three jobs in a row should pay that once. The
  // progress callback is re-read on every call so a kept worker still reports
  // to whichever screenshot is being read now.
  progress = onProgress;
  if (!pending) {
    pending = (async () => {
      const { createWorker } = await import("tesseract.js");
      const from = base();
      return (await createWorker("eng", 1, {
        workerPath: `${from}/worker.min.js`,
        // THE `.wasm.js` VARIANT, AND THE EXACT FILE. In a browser the library
        // `importScripts` the core, so it must be the build with the wasm
        // embedded — the bare `.wasm` pair is the Node layout, and a blob
        // worker cannot fetch a sibling file anyway. Naming the file rather
        // than the directory also stops the library asking for a relaxed-simd
        // build we do not ship.
        corePath: `${from}/tesseract-core-simd-lstm.wasm.js`,
        langPath: from,
        gzip: true,
        logger: (message: { status?: string; progress?: number }) => {
          if (message.status === "recognizing text" && typeof message.progress === "number") {
            progress?.(message.progress);
          }
        },
      })) as unknown as Worker;
    })().catch((error) => {
      // A failed start must not poison every later attempt.
      pending = null;
      throw error;
    });
  }
  return pending;
}

export async function releaseOcr(): Promise<void> {
  const started = pending;
  pending = null;
  progress = undefined;
  if (!started) return;
  try {
    await (await started).terminate();
  } catch {
    // Nothing to release.
  }
}


/** Reads the postings text off screenshots, in the order given. */
export async function readScreens(
  shots: Blob[],
  onProgress?: (progress: OcrProgress) => void,
): Promise<string> {
  const usable = shots.slice(0, MAX_SHOTS).filter((shot) => shot.size <= MAX_SHOT_BYTES);
  if (!usable.length) return "";
  const pages: string[] = [];
  for (const [index, shot] of usable.entries()) {
    const engine = await worker((ratio) =>
      onProgress?.({ shot: index + 1, shots: usable.length, ratio }),
    );
    onProgress?.({ shot: index + 1, shots: usable.length, ratio: 0 });
    const { data } = await engine.recognize(shot);
    pages.push(data.text || "");
  }
  return joinScreens(pages).slice(0, CLIP_MAX_DESCRIPTION);
}


const _WS = /[ \t]+/g;

function lines(page: string): string[] {
  return page
    .split(/\r?\n/)
    .map((line) => line.replace(_WS, " ").trim())
    .filter(Boolean);
}


/** Joins consecutive screenshots of one scrolling page.
 *
 *  THE OVERLAP IS THE PROBLEM. A person screenshots, scrolls by however much
 *  a thumb moves, and screenshots again, so the second picture repeats an
 *  arbitrary slice of the first. Left in, the tailoring prompt reads those
 *  sentences twice and duplicated requirements read as emphasis.
 *
 *  WHAT IS DROPPED: leading lines of the new page that the previous pages
 *  already stated. Walking from the top and stopping at the first line we
 *  have not seen handles the two cases a run-of-lines comparison did not —
 *  a shot that repeats the whole of the last one (measured: two shots of the
 *  same page came out doubled), and one whose seam re-wrapped so the repeated
 *  lines are not contiguous. Only the leading edge is considered, so a
 *  heading that legitimately recurs later in the posting survives. */
export function joinScreens(pages: string[]): string {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const page of pages) {
    const next = lines(page);
    let start = 0;
    // Compared on a squashed form: OCR renders the same line with different
    // spacing and stray punctuation in two shots, and an exact compare would
    // find no overlap at all.
    while (start < next.length && seen.has(squash(next[start]!))) start++;
    for (const line of next.slice(start)) {
      out.push(line);
      seen.add(squash(line));
    }
  }
  return out.join("\n").trim();
}


function squash(line: string): string {
  return line.toLowerCase().replace(/[^a-z0-9]/g, "");
}
