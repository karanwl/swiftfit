"use client";

import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  addCustomSection, addEntry, contactDetails, extraSectionKey, missingSectionKeys, type ResumeDraft,
} from "@/lib/resume-draft";
import {
  METRICS, pageFlowHeightIn, pt,
} from "@/lib/resume-metrics";
import {
  SECTION_LABELS, joinParts, orderedSectionKeys, readRef, resumePlan, writeRef,
  type Block, type Group, type Ref, type Section,
} from "@/lib/resume-plan";
import {
  AddHeadlineButton, BlockView, CHROME_WIDTH_PX, ChromeCluster, ChromeContext, Editable, PAGE,
  PendingHeadline, SectionHeading, blockGapPt, type Bind, type BulletActions,
} from "./resume-document";
import { SortableList } from "./sortable";
import type { Finding } from "@/lib/resume-findings";


























export interface SectionLayout {
  section_order: string[];
  hidden_sections: string[];


  margin_vertical_in?: number;
  margin_horizontal_in?: number;
  font_size_pt?: number;
  line_spacing?: number;
}







const SECTION_NOUN: Record<string, string> = {
  experience: "role",
  education: "entry",
  projects: "project",
  skills: "group",
  certifications: "certification",
};






const ADD_LABEL: Record<string, string> = {
  experience: "+ role",
  education: "+ education",
  projects: "+ project",
  skills: "+ skill group",
  certifications: "+ certification",
};

// The sections whose entries carry a headline line (`subtitle`) under their
// title. Education's second line is its location and a custom section's is its
// own `subheading`, which it already edits in place.
const HEADLINE_SECTIONS = new Set(["experience", "projects"]);

function addLabelFor(key: string): string {
  return ADD_LABEL[key] ?? "+ entry";
}

function groupLabel(section: Section, group: Group, index: number): string {
  // A section that is one indivisible run of content — a summary paragraph, a
  // certifications list — is named for the section itself. The accessible name
  // then matches the heading a sighted reader sees above it.
  if (!group.ref) return section.title;
  for (const block of group.blocks) {
    if (block.kind === "entry") {
      const name = block.parts[0]?.text;
      if (name) return name;
    }
    if (block.kind === "skill" && block.label.text) return block.label.text;
  }
  const noun = SECTION_NOUN[section.key] ?? `${section.title} item`;
  return `${noun} ${index + 1}`;
}









function SortableEntry({
  id, label, children, onRemove,
}: { id: string; label: string; children: React.ReactNode; onRemove: () => void }) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id });
  return (
    <div
      ref={setNodeRef}
      style={{ transform: CSS.Transform.toString(transform), transition }}
      className={`relative ${isDragging ? "opacity-60" : ""}`}
    >
      {/* Out of flow already — NOT `data-editor-chrome`, which means
          "in the flow but not in the document". Marking an absolutely
          positioned handle subtracts a height it never contributed.
          `ChromeCluster` is what keeps it a constant size on screen while the
          page it sits beside is drawn at a fraction of its real width. */}
      {/* SIDE BY SIDE, NOT STACKED. A cluster that keeps its size while the
          page shrinks is a cluster that can grow taller than the row it
          belongs to: stacked, these covered the entry below on any section
          whose entries are one line — a skill group, a certification. Two
          across is one line tall at every scale. */}
      <ChromeCluster side="left" top={6} className="flex items-start justify-between">
        <button
          type="button"
          {...attributes}
          {...listeners}
          aria-label={`Reorder ${label}`}
          className="hit-target hit-auto w-[10px] cursor-grab touch-none text-center text-[8pt] leading-none text-ink-4 hover:text-pen active:cursor-grabbing"
        >
          ⠿
        </button>
        <button
          type="button"
          onClick={onRemove}
          aria-label={`Remove ${label}`}
          className="hit-target hit-auto w-[10px] text-center text-[8pt] leading-none text-ink-4 hover:text-stamp"
        >
          ×
        </button>
      </ChromeCluster>
      {children}
    </div>
  );
}

function SortableSection({
  id, hidden, children, onToggleHidden,
}: {
  id: string;
  hidden: boolean;
  children: React.ReactNode;
  onToggleHidden: () => void;
}) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id });

  return (
    <section
      ref={setNodeRef}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
        // `flow-root`, so the heading's own gap stays INSIDE this element.
        // Without it that margin collapses out through the section, the
        // section's `offsetHeight` stops including it, and subtracting a
        // hidden section removes its content while leaving its gap behind —
        // so the measured length of the document depended on which sections
        // happened to be switched off.
        display: "flow-root",
      }}
      className={`group relative ${isDragging ? "opacity-60" : ""} ${hidden ? "opacity-40" : ""}`}
      // A HIDDEN SECTION IS NOT IN THE PDF, so it must not be in the height
      // either. It stays on screen — dimmed, with a + to bring it back —
      // because a section you cannot see is a section you cannot restore, but
      // it is chrome as far as the page count is concerned. Turning Projects
      // off used to change the picture and not the number.
      data-editor-chrome={hidden ? "" : undefined}
    >
      {/* The handle sits in the page margin so it never displaces the text it
          moves. Always rendered rather than hover-revealed: on touch there is
          no hover, and a control you cannot discover is not a control. */}
      <ChromeCluster side="left" top={10} className="flex items-start justify-between">
        <button
          type="button"
          {...attributes}
          {...listeners}
          aria-label={`Reorder ${id}`}
          className="hit-target hit-auto w-[10px] cursor-grab touch-none text-center text-[8pt] leading-none text-ink-3 hover:text-pen active:cursor-grabbing"
        >
          ⠿
        </button>
        <button
          type="button"
          onClick={onToggleHidden}
          aria-label={hidden ? `Show ${id}` : `Hide ${id}`}
          className="hit-target hit-auto w-[10px] text-center text-[8pt] leading-none text-ink-3 hover:text-pen"
        >
          {hidden ? "+" : "−"}
        </button>
      </ChromeCluster>
      {children}
    </section>
  );
}



function SectionGroups({
  section, resume, onChange, onRemove, onAdd, bindFor, findings,
}: {
  section: Section;
  resume: ResumeDraft;
  onChange: (next: ResumeDraft) => void;

  onRemove: Remove;

  onAdd?: () => void;
  bindFor: (label: string) => Bind;
  findings?: Record<string, Finding>;
}) {
  // Which entry's "+ headline" is open, by its ref. One at a time: opening a
  // second commits the first on blur anyway.
  const [pendingHeadline, setPendingHeadline] = useState<string | null>(null);

  // `first` counts PRINTABLE blocks: the section's `\vspace{0.75ex}` belongs to
  // the first line the PDF actually sets, not to an unfilled row the editor is
  // showing and the PDF is skipping.
  let printed = 0;
  const rendered = section.groups.map((group, index) => {
    const label = groupLabel(section, group, index);
    const bind = bindFor(label);

    // THE HEADLINE IS THE ENTRY'S `subtitle`, the italic line under its title
    // that every renderer (PDF, DOCX, LaTeX) already sets. Once it has text it
    // is edited in place like any other field; this is only the way to start
    // one.
    const headlineRef: Ref | null =
      HEADLINE_SECTIONS.has(section.key) && group.ref ? [...group.ref, "subtitle"] : null;
    const groupKey = group.ref?.join(".") ?? "";
    const canAddHeadline = headlineRef !== null && !String(readRef(resume, headlineRef) ?? "").trim();
    const headlineOpen = canAddHeadline && pendingHeadline === groupKey;

    const blocks: React.ReactNode[] = group.blocks.map((block) => {
      const first = group.printable && printed === 0;
      if (group.printable) printed += 1;
      return (
        <BlockView
          key={blockKey(block)}
          block={block}
          bind={bind}
          first={first}
          findings={findings}
          bullets={
            block.kind === "bullets"
              ? bulletActions(
                  resume,
                  block.ref,
                  onChange,
                  onRemove,
                  section.key === "certifications" ? addLabelFor(section.key) : undefined,
                  canAddHeadline && !headlineOpen ? (
                    <AddHeadlineButton
                      name={label}
                      className="ml-3"
                      onOpen={() => setPendingHeadline(groupKey)}
                    />
                  ) : undefined,
                )
              : undefined
          }
        />
      );
    });

    if (headlineOpen && headlineRef) {
      // Where it will print: after the title line, and after the location line
      // it joins when there is one.
      let at = 0;
      group.blocks.forEach((block, position) => {
        if (block.kind === "entry" || block.kind === "subtitle") at = position + 1;
      });
      blocks.splice(
        at,
        0,
        <div
          key="pending-headline"
          data-editor-chrome=""
          className="italic"
          style={{ marginTop: pt(METRICS.parskipPt) }}
        >
          <PendingHeadline
            name={label}
            onAdd={(text) => bind.write(headlineRef, text)}
            onClose={() => setPendingHeadline(null)}
          />
        </div>,
      );
    }
    return { group, label, blocks };
  });

  // A section whose groups are not individually addressable — a summary
  // paragraph, one certifications list — has nothing to sort or remove.
  // ITS BULLETS STILL DO: certifications are one list with no entry around it,
  // and reordering them is the whole point of that section.
  if (!section.groups.some((group) => group.ref)) {
    return (
      <div data-group-empty={section.groups.every((g) => !g.printable) ? "" : undefined}>
        {rendered.map(({ blocks }, index) => (
          <div key={index}>{blocks}</div>
        ))}
      </div>
    );
  }

  const ids = rendered.map((_, index) => `${section.key}-${index}`);
  return (
    <SortableList
      ids={ids}
      onReorder={(from, to) => onChange(reorderGroups(resume, section, from, to))}
    >
      {rendered.map(({ group, label, blocks }, index) => (
        <SortableEntry
          key={ids[index]}
          id={ids[index]!}
          label={label}
          onRemove={() => onRemove(label, removeGroup(resume, group))}
        >
          {/* An unfilled row is editor chrome: the PDF prints nothing for
              it, so it must not be measured as if it did. */}
          <div data-editor-chrome={group.printable ? undefined : ""}>{blocks}</div>
        </SortableEntry>
      ))}
      {onAdd && (
        /* EDITOR CHROME. A row that is not in the document must not be measured
           as if it were — the page count is read off this surface's height. */
        <div data-editor-chrome="">
          <button
            type="button"
            onClick={onAdd}
            className="hit-target hit-auto text-meta text-pen underline underline-offset-2"
            style={{ marginTop: pt(METRICS.parskipPt) }}
          >
            {addLabelFor(section.key)}
          </button>
        </div>
      )}
    </SortableList>
  );
}









function bulletActions(
  resume: ResumeDraft,
  ref: Ref,
  onChange: (next: ResumeDraft) => void,
  onRemove: Remove,
  addLabel?: string,
  extra?: React.ReactNode,
): BulletActions {
  const items = () => [...((readRef(resume, ref) as string[]) ?? [])];
  return {
    addLabel,
    extra,
    add: () => onChange(writeRef(resume, ref, [...items(), ""])),
    // Through `onRemove`, not `onChange`: a removal is the one edit that can
    // destroy work with a single press, so it is the one edit the surface
    // offers back.
    remove: (index) => {
      const next = items();
      next.splice(index, 1);
      onRemove("bullet", writeRef(resume, ref, next));
    },
    reorder: (from, to) => onChange(writeRef(resume, ref, moved(items(), from, to))),
  };
}


type Remove = (label: string, next: ResumeDraft) => void;


function moved<T>(list: T[], from: number, to: number): T[] {
  const next = [...list];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}



function blockKey(block: Block): string {
  if (block.kind === "para") return `para:${block.ref.join(".")}`;
  if (block.kind === "skill") return `skill:${block.items.ref?.join(".")}`;
  if (block.kind === "bullets") return `bullets:${block.ref.join(".")}`;
  if (block.kind === "entry") return `entry:${block.right.ref?.join(".")}`;
  return `subtitle:${block.parts[0]?.ref?.join(".")}`;
}



function listAndIndex(ref: Ref): { list: Ref; index: number } {
  return { list: ref.slice(0, -1), index: Number(ref[ref.length - 1]) };
}

function removeGroup(resume: ResumeDraft, group: Group): ResumeDraft {
  if (!group.ref) return resume;
  const { list, index } = listAndIndex(group.ref);
  const items = [...((readRef(resume, list) as unknown[]) ?? [])];
  items.splice(index, 1);
  return writeRef(resume, list, items);
}

function reorderGroups(resume: ResumeDraft, section: Section, from: number, to: number): ResumeDraft {
  const ref = section.groups[from]?.ref;
  if (!ref) return resume;
  const { list } = listAndIndex(ref);
  return writeRef(resume, list, moved((readRef(resume, list) as unknown[]) ?? [], from, to));
}














function AddSection({
  missing, onAdd, onAddCustom,
}: {
  missing: string[];
  onAdd: (key: string) => void;
  onAddCustom: (title: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");

  function submitCustom(): void {
    const clean = title.trim();
    if (!clean) return;
    onAddCustom(clean);
    setTitle("");
    setOpen(false);
  }

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="hit-target hit-auto text-meta text-pen underline underline-offset-2"
        style={{ marginTop: pt(METRICS.parskipPt) }}
      >
        + section
      </button>
    );
  }
  return (
    <div
      className="border border-dashed border-rule-strong p-3"
      style={{ marginTop: pt(METRICS.parskipPt) }}
    >
      <div className="flex flex-wrap items-center gap-2">
        {missing.map((key) => (
          <button
            key={key}
            type="button"
            onClick={() => {
              onAdd(key);
              setOpen(false);
            }}
            className="hit-target hit-auto border border-rule px-2 py-1 text-meta text-ink hover:border-pen"
          >
            {SECTION_LABELS[key] ?? key}
          </button>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <input
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              submitCustom();
            }
            if (event.key === "Escape") setOpen(false);
          }}
          placeholder="Publications, Volunteering, Languages…"
          aria-label="New section name"
          className="min-w-0 flex-1 border border-rule bg-field px-2 py-1 text-meta text-ink"
        />
        <button
          type="button"
          onClick={submitCustom}
          className="hit-target hit-auto border border-rule px-2 py-1 text-meta text-ink hover:border-pen"
        >
          Add
        </button>
        <button
          type="button"
          onClick={() => setOpen(false)}
          className="hit-target hit-auto px-2 py-1 text-meta text-ink-3 hover:text-ink"
        >
          Cancel
        </button>
      </div>
    </div>
  );
}













function PendingSummary({
  spacing, onChange, onDismiss,
}: {
  spacing: number;
  onChange: (text: string) => void;
  onDismiss: () => void;
}) {
  return (
    <div data-editor-chrome="">
      <SectionHeading title={SECTION_LABELS.summary!} spacing={spacing} />
      <p style={{ marginTop: pt(METRICS.parskipPt) }}>
        <Editable
          value=""
          ariaLabel="Professional summary"
          placeholder="A short summary"
          multiline
          onChange={(next) => (next.trim() ? onChange(next) : onDismiss())}
        />
      </p>
    </div>
  );
}

export function ResumeCanvas<L extends SectionLayout>({
  resume, layout, onResumeChange, onLayoutChange,
  estimatedPages, pageCount, pageCountUncertain = false, pendingEdit = false,
  pageBudget, overBudget = false, underFilled = false, onFitToBudget, fitting = false,
  findings,
  measuredPages, lastPageFillRatio, densitySatisfied,
}: {
  resume: ResumeDraft;
  layout: L;
  onResumeChange: (next: ResumeDraft) => void;
  onLayoutChange: (next: L) => void;


  estimatedPages?: number;

  pageCount?: number;



  pageCountUncertain?: boolean;

  pageBudget?: number;

  overBudget?: boolean;

  // THE OTHER WAY TO MISS THE BUDGET. Over-length got a red caption and a
  // button; a 0.77-page resume got "Fits one page" in the same neutral tone
  // as a good one. The server decides the threshold (`UNDER_FILL_FLOOR`),
  // the way it decides `over_budget`, and this is the caption's half.
  underFilled?: boolean;

  onFitToBudget?: () => void;
  fitting?: boolean;


  pendingEdit?: boolean;

  // THE MEASURED VERDICT, when the server has one. `measuredPages` is the page
  // count read back from the rendered PDF (not a fraction of a page and not an
  // estimate), `lastPageFillRatio` is how much of the final page's usable
  // height that document occupies, and `densitySatisfied` is the server's own
  // answer to "does this page meet the bar". Their absence is what keeps a
  // legacy run's caption honest about being an estimate.
  measuredPages?: number;
  lastPageFillRatio?: number;
  densitySatisfied?: boolean;





  findings?: Record<string, Finding>;
}) {
  const marginY = layout.margin_vertical_in ?? METRICS.marginIn;
  const marginX = layout.margin_horizontal_in ?? METRICS.marginIn;
  const fontPt = layout.font_size_pt ?? METRICS.fontPt;
  const spacing = layout.line_spacing ?? 1;

  // AN EMPTY ORDER IS NOT AN EMPTY RESUME. `section_order` is [] until a layout
  // has been stored for the run, and older runs have none at all. The plan
  // applies the backend's own rule for that (`orderedSectionKeys`) rather than
  // this file's guess at a canonical order, which is what it used to hold —
  // and which ignored the model's own `section_order` entirely.
  const plan = useMemo(
    () => resumePlan(resume, layout.section_order, layout.hidden_sections),
    [resume, layout.section_order, layout.hidden_sections],
  );
  const contact = contactDetails(resume.contact);

  // THE HEADLINE UNDER THE NAME is `target_title`: it leads the centred
  // contact line in the editor, the PDF and the DOCX. Whitespace is no title.
  const headlineText = (resume.target_title ?? "").trim();
  const [pendingTitle, setPendingTitle] = useState(false);

  const sectionKeys = plan.sections.map((section) => section.key);









  function addSection(key: string, next: ResumeDraft): void {
    onResumeChange(next);
    if (sectionKeys.includes(key)) return;
    onLayoutChange({ ...layout, section_order: [...sectionKeys, key] });
  }

  function bindFor(label: string): Bind {
    return {
      label,
      read: (ref) => {
        const value = readRef(resume, ref);
        // A skills group edits as one comma-separated line, which is how the
        // PDF sets it and how it reads.
        return Array.isArray(value) ? value.join(", ") : String(value ?? "");
      },
      write: (ref, next) => {
        // A CUSTOM SECTION'S KEY IS ITS TITLE, so renaming one renames its key
        // — and the layout's saved order still names the old one. Left alone,
        // the section the user just renamed jumps to the bottom of the resume.
        if (ref.length === 3 && ref[0] === "extra_sections" && ref[2] === "title") {
          const previous = resume.extra_sections[ref[1] as number]?.key;
          const renamed = extraSectionKey(next);
          if (previous && previous !== renamed) {
            onLayoutChange({
              ...layout,
              section_order: sectionKeys.map((key) => (key === previous ? renamed : key)),
              hidden_sections: layout.hidden_sections.map((key) =>
                key === previous ? renamed : key,
              ),
            });
          }
        }
        onResumeChange(writeDraft(resume, ref, next));
      },
    };
  }


  // FIT BY SCALING, NOT BY REFLOWING.
  //
  // The page is 8.5in wide and the document's line breaks depend on that. Left
  // to shrink — which is what `maxWidth: 100%` did — a 390px phone reflowed
  // every paragraph into a 338px column, so the thing on screen broke its lines
  // nowhere near where the PDF does. It was legible and it was a different
  // document.
  //
  // Scaling keeps the page exactly 8.5in in its own coordinate space and shows
  // it smaller, so what is on screen IS the download: same wrap points, same
  // page break, same everything, at a fraction of the size.
  const shellRef = useRef<HTMLDivElement | null>(null);
  const sheetRef = useRef<HTMLElement | null>(null);
  const [shellWidth, setShellWidth] = useState(0);
  const [sheetHeight, setSheetHeight] = useState(0);
  useEffect(() => {
    const node = shellRef.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const read = () => setShellWidth(node.getBoundingClientRect().width);
    read();
    const observer = new ResizeObserver(read);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const node = sheetRef.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    // `offsetHeight`, NOT `getBoundingClientRect()`. The rect is measured AFTER
    // the transform, so reading it here and multiplying by `scale` again
    // reserved scale² of the real height — about a sixth of the page on a
    // phone. Everything from Work Experience down was drawn outside its box and
    // the layout panel sat on top of it.
    const read = () => setSheetHeight(node.offsetHeight);
    read();
    const observer = new ResizeObserver(read);
    observer.observe(node);
    return () => observer.disconnect();
  }, [resume, layout]);
  const naturalWidthPx = METRICS.pageWidthIn * 96;
  //  Never scale UP: a 10in-wide column would just blur a letter page.
  const scale = shellWidth > 0 ? Math.min(1, shellWidth / naturalWidthPx) : 1;

  // THE CONTROLS DO NOT SHRINK WITH THE PAGE. `1 / scale` cancels the sheet's
  // own transform, so a handle is the size it is on a desktop at every width —
  // on a phone that is the difference between a 5px target and a real one.
  //
  // CAPPED BY THE MARGIN the cluster lives in, and the cap is scale-free: a
  // cluster's on-screen width is `CHROME_WIDTH_PX × counter × scale` and the
  // margin's is `marginX × 96 × scale`, so the page's own scale cancels and
  // what is left is how much gutter the user's layout leaves. Without it, a
  // 0.3in margin — which the layout panel allows — put the controls out over
  // the text they belong to.
  const chromeScale = Math.max(
    1,
    Math.min(1 / scale, (marginX * 96 - 4) / CHROME_WIDTH_PX),
  );

  // WHERE THE BREAK FALLS, not whether it exists.
  //
  // This measures the flowed HTML so the dashed page line can be drawn. It is
  // NOT the page verdict — that comes from the server, which estimates against
  // the same geometry LaTeX uses and is calibrated to real pdflatex output.
  //
  // `data-editor-chrome` is subtracted because a lot of what is on this surface
  // is not in the document: the "+ bullet" affordances, the drag handles, a
  // hidden section, a row the user started and has not filled in. Counting
  // them measured the EDITOR rather than the resume, and on a long document at
  // 8.5pt the over-read reached 30%.
  const contentRef = useRef<HTMLDivElement | null>(null);
  const [contentIn, setContentIn] = useState(0);
  useEffect(() => {
    const node = contentRef.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const read = () => {
      // `offsetHeight`, NOT `getBoundingClientRect()`. The rect is measured
      // AFTER the page's scale transform, so on a 390px phone — where the sheet
      // is drawn at about 0.45 — every height read here came back at 45% of the
      // document's real size, and the page count with it. `offsetHeight` is the
      // untransformed layout height, which is the one 8.5in is expressed in.
      // 96 CSS px per inch is the fixed CSS reference pixel, not a guess.
      let px = node.offsetHeight;
      // OUTERMOST CHROME ONLY. A hidden section is chrome, and so is the "+
      // bullet" row inside it — counting both subtracts that row twice, and
      // the document gets shorter every time a section with bullets is
      // switched off.
      for (const chrome of node.querySelectorAll(
        "[data-editor-chrome]:not([data-editor-chrome] *)",
      )) {
        px -= (chrome as HTMLElement).offsetHeight;
      }
      setContentIn(Math.max(0, px) / 96);
    };
    read();
    const observer = new ResizeObserver(read);
    observer.observe(node);
    return () => observer.disconnect();
  }, [resume, layout]);

  // ONE PAGE OF PDF, MEASURED HERE. The browser breaks lines greedily and runs
  // a few percent long against TeX, so a page's worth of document is a few
  // percent MORE flowed height than `\textheight`. Drawing the break at a
  // literal 11in is what made a resume that compiles to one page announce two.
  // Which sections this resume does not have yet, minus the one already being
  // typed into — offering "Summary" while an empty summary sits open above is
  // an offer to add the thing that is already there.
  const [pendingSummary, setPendingSummary] = useState(false);
  const missing = missingSectionKeys(resume).filter(
    (key) => !sectionKeys.includes(key) && !(key === "summary" && pendingSummary),
  );

  // ONE STEP BACK FROM A DELETION.
  //
  // Every other control here is reversible by doing the opposite: a hidden
  // section un-hides, a dragged bullet drags back. Removal is not, and it is
  // the one on the smallest target — a mis-tap on a phone used to cost a
  // bullet, or a whole job, with nothing to do about it.
  //
  // IT HOLDS THE DRAFT THAT PRODUCED IT, NOT A TIMER. A saved draft goes stale
  // the moment anything else is edited: restoring it then would silently throw
  // away every keystroke since. So the offer stands only while the draft on
  // screen is still the exact object the removal returned — `writeRef` builds
  // a new one for every edit, so identity answers that with no bookkeeping and
  // no window in which undo can quietly do damage.
  const [removed, setRemoved] = useState<
    { label: string; before: ResumeDraft; after: ResumeDraft } | null
  >(null);
  const undoable = removed && removed.after === resume ? removed : null;
  const remove: Remove = (label, next) => {
    setRemoved({ label, before: resume, after: next });
    onResumeChange(next);
  };

  const pageFlowIn = pageFlowHeightIn(marginY);
  // The editor's own geometric estimate, used only when the server has no
  // measured answer for this content. Renamed from `measuredPages`, which is
  // now the server's actual page-tree count below — one of them is a
  // measurement and the other is arithmetic on the editor's own box heights,
  // and the caption must not call the second one the first.
  const geometricPages = Math.max(1, Math.ceil(contentIn / pageFlowIn - 0.02) || 1);

  // THE VERDICT COMES FROM THE SERVER, and the rounding rule lives there too,
  // next to the compile measurements that justify it. Two estimators
  // disagreeing in the same panel is how a user ends up trusting neither.
  // Falls back to the measurement for runs stored before the server began
  // recording it, and while an unsaved edit means the server's number is for
  // slightly different content.
  const serverPages = pageCount && pageCount > 0 && !pendingEdit ? pageCount : null;
  // THE PAGE TREE, NOT A FRACTION OF ONE. `page_verdict` renders the document
  // and reads each page's occupancy back, so when the API sends these fields
  // they are measurements — and the caption must stop calling them estimates.
  // Runs stored before that verdict existed (and unsaved edits) fall back to
  // the legacy fields above.
  const rendered = measuredPages !== undefined && measuredPages > 0 && !pendingEdit;
  const pages = (rendered ? measuredPages : serverPages) ?? geometricPages;
  const breaks = Math.max(pages, geometricPages) - 1;

  return (
    <ChromeContext.Provider value={{ scale: chromeScale, marginIn: marginX }}>
      {/* Stacked below `sm`. The verdict and its caveat are two full phrases,
          and on a 390px phone `justify-between` broke both of them across
          lines at once. */}
      {/* THE COUNT, AGAINST WHAT WAS ASKED FOR.
          "2 pages" was printed here in the same neutral caption as "Fits one
          page", to users whose stored preference says one page. Both are true
          sentences; only one of them is the news. Measured over the corpus,
          the fitter has never produced this state — every over-length resume
          got there through the sliders below — so it is a question for the
          reader, not a defect report, and it comes with the way back. */}
      <div className="mb-2 flex flex-col gap-0.5 sm:flex-row sm:items-baseline sm:justify-between sm:gap-3">
        <span className={`caption ${(overBudget || underFilled) && !pendingEdit ? "text-flag" : ""}`}>
          {pages === 1 ? "Fits one page" : `${pages} pages`}
          {rendered && lastPageFillRatio !== undefined ? (
            <span className="ml-2 font-mono text-micro text-ink-3">
              {Math.round(lastPageFillRatio * 100)}% of the last page
            </span>
          ) : serverPages !== null && estimatedPages !== undefined ? (
            <span className="ml-2 font-mono text-micro text-ink-3">
              {estimatedPages.toFixed(2)} pages
            </span>
          ) : null}
        </span>
        <span className="flex flex-wrap items-baseline gap-2 text-meta text-ink-3">
          {pendingEdit ? (
            "Unsaved edit. The count updates when it saves."
          ) : overBudget ? (
            <>
              <span className="text-flag">
                You asked for {pageBudget === 1 ? "one page" : `${pageBudget} pages`}.
              </span>
              {onFitToBudget && (
                <button
                  type="button"
                  onClick={onFitToBudget}
                  disabled={fitting}
                  className="hit-target hit-auto text-pen underline underline-offset-2 disabled:opacity-60"
                >
                  {fitting
                    ? "Fitting…"
                    : `Fit to ${pageBudget === 1 ? "one page" : `${pageBudget} pages`}`}
                </button>
              )}
            </>
          ) : underFilled ? (
            // THE LAYOUT HAS ALREADY BEEN SPENT BY THE TIME THIS SHOWS. The
            // fitter opens margins and leading (never type) on a short page,
            // so this caption means the page is thin WITH that done — which
            // leaves only the content, and the one person who can add a fact
            // the source does not state. Hence the interview, not a slider.
            <>
              <span className="text-flag">
                {lastPageFillRatio !== undefined
                  ? `Still fills ${Math.round(lastPageFillRatio * 100)}% of ${pageBudget === 1 || !pageBudget ? "the page" : `${pageBudget} pages`} with the margins already opened.`
                  : estimatedPages !== undefined
                    ? `Still fills ${Math.round(estimatedPages * 100)}% of ${pageBudget === 1 || !pageBudget ? "the page" : `${pageBudget} pages`} with the margins already opened.`
                    : "The page is under-filled with the margins already opened."}
              </span>
              <span>
                The original resume states too few results to fill the rest.{" "}
                <Link
                  href="/settings"
                  className="hit-target hit-auto text-pen underline underline-offset-2"
                >
                  Strengthen the weak lines
                </Link>
              </span>
            </>
          ) : rendered && densitySatisfied === false ? (
            // MEASURED, AND SHORT OF THE BAR WITHOUT BEING OVER OR UNDER IT —
            // the one remaining way `density_satisfied` can be false: the
            // document prints outside the margins it was set to.
            "Measured. Something on this page prints outside its margins."
          ) : rendered ? (
            // A NUMBER READ BACK FROM THE PAGE TREE. Saying "estimated" beside
            // it — as this did before the server started measuring — is the
            // caption calling its own evidence a guess.
            "Measured from the rendered PDF. This count is exact."
          ) : pageCountUncertain ? (
            "Close to the limit. Compile to be sure."
          ) : (
            "Estimated. Compile the PDF for the exact break."
          )}
        </span>
      </div>

      {/* WHERE UNDO HAS TO BE: outside the sheet, and stuck to the top of the
          viewport. Inside it, it would be drawn at the page's scale — the very
          thing that made the × too small to trust — and below the fold, it
          would be an offer nobody scrolled back up to find. `hit-target`
          without `hit-auto`, unlike everything in the margins, because out
          here 44px is 44px. */}
      {undoable && (
        <div className="sticky top-0 z-20 mb-2 flex items-center justify-between gap-3 rounded-s border border-rule-strong bg-field px-3 py-2">
          <span className="text-meta text-ink-2">Removed {undoable.label}.</span>
          <button
            type="button"
            onClick={() => {
              onResumeChange(undoable.before);
              setRemoved(null);
            }}
            className="hit-target text-meta text-pen underline underline-offset-2"
          >
            Undo
          </button>
        </div>
      )}

      {/* The scaled page reserves its real estate here: a transform does not
          affect layout, so without this the surrounding page would leave a
          full-size gap under a shrunken sheet. */}
      <div className="overflow-x-auto">
        <div
          ref={shellRef}
          className="w-full"
          style={scale < 1 ? { height: sheetHeight * scale } : undefined}
        >
          <article
            ref={sheetRef as React.RefObject<HTMLElement>}
            className="relative bg-field text-ink shadow-lift"
            style={{
              width: `${METRICS.pageWidthIn}in`,
              transform: scale < 1 ? `scale(${scale})` : undefined,
              transformOrigin: "top left",
              margin: scale < 1 ? 0 : "0 auto",
              minHeight: `${Math.max(METRICS.pageHeightIn, contentIn + 2 * marginY)}in`,
              padding: `${marginY}in ${marginX}in`,
              fontSize: `${fontPt}pt`,
              lineHeight: METRICS.leading * spacing,
              // THE SAME FAMILY THE PDF IS SET IN. `helvet` on the TeX side is
              // URW Nimbus Sans; Helvetica and Arial are metric-compatible with
              // it, so the same text occupies very nearly the same width in both
              // renderers. Deliberately NOT a `--font-*` token: this must not
              // follow the app's typography.
              fontFamily: METRICS.fontFamily,
            }}
          >
            {/* Where each sheet ends. Drawn over the flow rather than between two
                stacked sheets: the content is one flow, and splitting it into
                real separate boxes would need it to break at a measured point —
                the one thing this cannot do honestly. */}
            {Array.from({ length: breaks }, (_, index) => (
              <div
                key={index}
                aria-hidden
                className="pointer-events-none absolute right-0 left-0 border-t border-dashed border-rule-strong"
                style={{ top: `${marginY + (index + 1) * pageFlowIn}in` }}
              >
                <span className="absolute -top-2 right-2 bg-field px-1 text-[8pt] text-ink-3">
                  page {index + 2}
                </span>
              </div>
            ))}

            {/* `flow-root` for the same reason one level up: the first section's
                gap must be inside the measured box, not collapsed out of it. */}
            <div ref={contentRef} data-resume-content="" style={{ display: "flow-root" }}>
              {plan.header && (
                <header
                  className="relative text-center"
                  // `center` is a trivlist: `\topsep` above and below. Padding,
                  // not margin — a margin here would collapse into the first
                  // section's `\parskip` and the gap would silently vanish.
                  style={{
                    paddingTop: pt(METRICS.listTopsepPt),
                    paddingBottom: pt(METRICS.listTopsepPt),
                  }}
                >
                  <h1
                    className="font-bold"
                    // `\LARGE` is FIXED at 17.28pt by the document class. It does
                    // not follow the layout panel's font size, and no letter
                    // spacing: `tracking-tight` here made the name 2% narrower
                    // than the PDF sets it.
                    style={{ fontSize: pt(METRICS.namePt), lineHeight: METRICS.leading * spacing }}
                  >
                    <Editable
                      value={resume.name}
                      display={plan.header.name.text}
                      ariaLabel="Your name"
                      placeholder={plan.header.name.placeholder}
                      onChange={(name) => onResumeChange({ ...resume, name })}
                    />
                  </h1>
                  {/* OUT OF FLOW, beside the name: a row of its own here would
                      push the whole document down from the page-break line. */}
                  {!headlineText && !pendingTitle && (
                    <span className="absolute top-0 right-0">
                      <AddHeadlineButton name="your name" onOpen={() => setPendingTitle(true)} />
                    </span>
                  )}
                  {/* THE HEADLINE IS ITS OWN LINE, `\parskip` under the name, as
                      every renderer sets it. While it is being started it is
                      chrome: nothing is in the document until it is written. */}
                  {headlineText ? (
                    <p style={{ marginTop: pt(METRICS.parskipPt) }}>
                      <Editable
                        value={resume.target_title ?? ""}
                        display={plan.header.headline.text}
                        ariaLabel="Headline under your name"
                        onChange={(target_title) => onResumeChange({ ...resume, target_title })}
                      />
                    </p>
                  ) : pendingTitle ? (
                    <p data-editor-chrome="" style={{ marginTop: pt(METRICS.parskipPt) }}>
                      <PendingHeadline
                        name="your name"
                        onAdd={(target_title) => onResumeChange({ ...resume, target_title })}
                        onClose={() => setPendingTitle(false)}
                      />
                    </p>
                  ) : null}
                  <p style={{ marginTop: pt(METRICS.parskipPt) }}>
                    <span className="inline-flex flex-wrap items-center justify-center gap-x-1">
                      <Editable
                        value={contact.email}
                        display={contact.email}
                        ariaLabel="Email"
                        placeholder="email"
                        onChange={(email) =>
                          onResumeChange({ ...resume, contact: { ...contact, email } })
                        }
                      />
                      <span aria-hidden="true">·</span>
                      <Editable
                        value={contact.phone}
                        display={contact.phone}
                        ariaLabel="Phone"
                        placeholder="phone"
                        onChange={(phone) =>
                          onResumeChange({ ...resume, contact: { ...contact, phone } })
                        }
                      />
                      <span aria-hidden="true">·</span>
                      <Editable
                        value={contact.location}
                        display={contact.location}
                        ariaLabel="Location"
                        placeholder="city"
                        onChange={(location) =>
                          onResumeChange({ ...resume, contact: { ...contact, location } })
                        }
                      />
                    </span>
                  </p>
                </header>
              )}

              <SortableList
                ids={sectionKeys}
                onReorder={(from, to) =>
                  onLayoutChange({ ...layout, section_order: moved(sectionKeys, from, to) })
                }
              >
                {plan.sections.map((section, index) => (
                  <SortableSection
                    key={section.key}
                    id={section.key}
                    hidden={section.hidden}
                    onToggleHidden={() =>
                      onLayoutChange({
                        ...layout,
                        hidden_sections: section.hidden
                          ? layout.hidden_sections.filter((entry) => entry !== section.key)
                          : [...layout.hidden_sections, section.key],
                      })
                    }
                  >
                    <SectionHeading
                      title={section.title}
                      field={
                        section.title_ref
                          ? { text: section.title, ref: section.title_ref, placeholder: "" }
                          : null
                      }
                      bind={bindFor(section.title)}
                      spacing={spacing}
                      first={index === 0}
                    />
                    <SectionGroups
                      section={section}
                      resume={resume}
                      onChange={onResumeChange}
                      onRemove={remove}
                      onAdd={() => addSection(section.key, addEntry(resume, section.key))}
                      bindFor={bindFor}
                      findings={findings}
                    />
                </SortableSection>
                ))}
              </SortableList>

              {/* The summary is the only section with no row to add — see
                  `PendingSummary`. Shown only while the resume has none and the
                  user has asked for one. */}
              {pendingSummary && !sectionKeys.includes("summary") && (
                <PendingSummary
                  spacing={spacing}
                  onChange={(text) => {
                    setPendingSummary(false);
                    addSection("summary", { ...resume, summary: text });
                  }}
                  onDismiss={() => setPendingSummary(false)}
                />
              )}

              {/* CHROME, so the page count does not include it. */}
              <div data-editor-chrome="">
                <AddSection
                  missing={missing}
                  onAdd={(key) => {
                    if (key === "summary") {
                      setPendingSummary(true);
                      return;
                    }
                    addSection(key, addEntry(resume, key));
                  }}
                  onAddCustom={(title) => {
                    const added = addCustomSection(resume, title);
                    addSection(added.key, added.resume);
                  }}
                />
              </div>
            </div>
          </article>
        </div>
      </div>
    </ChromeContext.Provider>
  );
}








function writeDraft(resume: ResumeDraft, ref: Ref, next: string): ResumeDraft {
  const last = ref[ref.length - 1];
  if (last === "items" && ref[0] === "skills") {
    const parsed = next.split(",").map((item) => item.trim()).filter(Boolean);
    if (!parsed.length) {
      const groupRef = ref.slice(0, -1);
      const { list, index } = listAndIndex(groupRef);
      const groups = [...((readRef(resume, list) as unknown[]) ?? [])];
      groups.splice(index, 1);
      return writeRef(resume, list, groups);
    }
    return writeRef(resume, ref, parsed);
  }
  // A bullet emptied to nothing is deleted: on a document surface there is no
  // room for a remove button per line, and an empty bullet renders as a stray
  // dot in the PDF.
  const parentIsBulletList =
    typeof last === "number" &&
    (ref[ref.length - 2] === "bullets" || ref[ref.length - 2] === "certifications" || ref[0] === "certifications");
  if (parentIsBulletList && !next.trim()) {
    const { list, index } = listAndIndex(ref);
    const items = [...((readRef(resume, list) as unknown[]) ?? [])];
    items.splice(index, 1);
    return writeRef(resume, list, items);
  }
  return writeRef(resume, ref, next);
}

export { orderedSectionKeys, joinParts, blockGapPt, PAGE };
