"use client";

import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { createContext, useContext, useEffect, useRef, useState } from "react";
import {
  HEADING_RULE_GAP_PT, HEADING_SPACE_ABOVE_PT, HEADING_SPACE_BELOW_PT, METRICS, pt,
} from "@/lib/resume-metrics";
import { joinParts, type Block, type Field, type Ref, type Run } from "@/lib/resume-plan";
import { findingKey, type Finding } from "@/lib/resume-findings";
import { SortableList } from "./sortable";






























export const PAGE = {
  fontFamily: METRICS.fontFamily,
  widthIn: METRICS.pageWidthIn,
  heightIn: METRICS.pageHeightIn,
  marginIn: METRICS.marginIn,
  fontPt: METRICS.fontPt,
  leading: METRICS.leading,
} as const;




















export interface ChromeMetrics {

  scale: number;

  marginIn: number;
}

export const ChromeContext = createContext<ChromeMetrics>({
  scale: 1,
  marginIn: METRICS.marginIn,
});






export const CHROME_WIDTH_PX = 22;








export function ChromeCluster({
  side, top, className = "", children,
}: {
  side: "left" | "right";

  top: number;
  className?: string;
  children: React.ReactNode;
}) {
  const { scale, marginIn } = useContext(ChromeContext);
  return (
    <div
      className={`absolute ${className}`}
      style={{
        top,
        width: CHROME_WIDTH_PX,
        // 2px off the sheet's own edge on the left; 2px off the text column on
        // the right. Both are inside the printed margin, so nothing here can
        // overlap a line of the resume.
        ...(side === "left"
          ? { left: `calc(2px - ${marginIn}in)` }
          : { left: "100%", marginLeft: 2 }),
        transform: `scale(${scale})`,
        transformOrigin: "left top",
      }}
    >
      {children}
    </div>
  );
}

interface EditableProps {
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  multiline?: boolean;
  className?: string;
  ariaLabel: string;







  display?: React.ReactNode;

  // A FIELD THAT DOES NOT EXIST YET opens already editing: "+ headline" is a
  // request to type, and a second click on a placeholder would be a tax on it.
  startEditing?: boolean;

  // Called whenever editing ends — committed, unchanged, or abandoned — so a
  // caller holding a not-yet-written field can put its affordance back.
  onClose?: () => void;
}














export function Editable({
  value, onChange, placeholder, multiline, className = "", ariaLabel, display, startEditing, onClose,
}: EditableProps) {
  const [editing, setEditing] = useState(Boolean(startEditing));
  const [draft, setDraft] = useState(value);
  const ref = useRef<HTMLTextAreaElement | HTMLInputElement | null>(null);

  useEffect(() => {
    if (!editing) setDraft(value);
  }, [value, editing]);

  useEffect(() => {
    const field = ref.current;
    if (!editing || !field) return;
    field.focus();

    // SELECT-ALL ONLY WHERE REPLACING IS THE POINT, AND THIS COST A BULLET.
    //
    // Every field entered edit mode with `select()`, so the first keystroke
    // replaced the whole value. On a date or a job title that is the courtesy
    // it is meant to be — you clicked it to put something else there. On a
    // bullet it is destruction: a 95-character sentence became "X" when a
    // click was followed by two characters, and it autosaved.
    //
    // AND THE UNDO CANNOT CATCH IT. `_removes_content` on the backend arms the
    // one snapshot slot by COUNTING entries — experience rows, education rows,
    // skills groups, section items. It never looks at bullets or at text
    // length, so rewriting a bullet down to one letter is not "removing
    // content" and no snapshot is taken. The text is simply gone.
    //
    // `multiline` is exactly the set at risk — bullets, the summary, skills
    // lists — so the caret goes to the end and the click adds to what is
    // there instead of standing in for it.
    if (multiline) {
      const end = field.value.length;
      field.setSelectionRange(end, end);
      return;
    }
    field.select();
  }, [editing, multiline]);

  function commit() {
    setEditing(false);
    if (draft !== value) onChange(draft);
    onClose?.();
  }

  function abandon() {
    setDraft(value);
    setEditing(false);
    onClose?.();
  }

  if (!editing) {
    return (
      <span
        role="button"
        tabIndex={0}
        aria-label={`${ariaLabel}, click to edit`}
        onClick={() => setEditing(true)}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            setEditing(true);
          }
        }}
        className={`cursor-text decoration-rule-strong decoration-dotted underline-offset-4 hover:decoration-pen ${
          value ? "underline" : "text-ink-3 underline"
        } ${className}`}
      >
        {value ? (display ?? value) : placeholder || "-"}
      </span>
    );
  }

  const shared = {
    value: draft,
    onChange: (e: React.ChangeEvent<HTMLTextAreaElement | HTMLInputElement>) => setDraft(e.target.value),
    onBlur: commit,
    // A BULLET ROW IS ITS OWN DRAG HANDLE, and this is the one place that must
    // not be: dragging across a live input is how anyone selects text in it.
    // Without this the selection gesture lifted the row instead.
    onPointerDown: (event: React.PointerEvent) => event.stopPropagation(),
    "aria-label": ariaLabel,
    className: `w-full border border-pen bg-field-2 px-1 ${className}`,
  };

  if (multiline) {
    return (
      <textarea
        {...shared}
        ref={ref as React.Ref<HTMLTextAreaElement>}
        rows={Math.max(2, draft.split("\n").length)}
        // Enter inserts a newline here; Escape abandons. Commit is on blur or
        // Cmd/Ctrl+Enter, because a bullet legitimately contains newlines.
        onKeyDown={(event) => {
          if (event.key === "Escape") abandon();
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) commit();
        }}
      />
    );
  }
  return (
    <input
      {...shared}
      ref={ref as React.Ref<HTMLInputElement>}
      onKeyDown={(event) => {
        if (event.key === "Enter") commit();
        if (event.key === "Escape") abandon();
      }}
    />
  );
}


export function RunText({ runs }: { runs: Run[] }) {
  return (
    <>
      {runs.map((run, index) =>
        run.bold ? <strong key={index} className="font-bold">{run.text}</strong> : <span key={index}>{run.text}</span>,
      )}
    </>
  );
}


export interface Bind {
  read: (ref: Ref) => string;
  write: (ref: Ref, next: string) => void;

  label: string;
}


function FieldText({
  field, bind, name, multiline, className,
}: {
  field: Field;
  bind: Bind;
  name: string;
  multiline?: boolean;
  className?: string;
}) {
  if (!field.ref) return <span className={className}>{field.text}</span>;
  const raw = bind.read(field.ref);
  return (
    <Editable
      value={raw}
      // The document's own text, not the raw field: the PDF folds every dash
      // variant to a hyphen, and an editor showing the em dash is showing a
      // character the download does not contain.
      display={field.text}
      placeholder={field.placeholder}
      ariaLabel={name}
      multiline={multiline}
      className={className}
      onChange={(next) => bind.write(field.ref!, next)}
    />
  );
}


export function SectionHeading({
  title, field, bind, spacing, first,
}: {
  title: string;
  field?: Field | null;
  bind?: Bind;
  spacing: number;


  first?: boolean;
}) {
  return (
    <h2
      className="font-bold uppercase"
      style={{
        // `\parskip` above the section, then the heading's own `\vspace{0.6ex}`.
        marginTop: pt(METRICS.parskipPt + HEADING_SPACE_ABOVE_PT),
        // `\large` is FIXED at 12pt by the document class — it does not follow
        // the layout panel's font size, and a heading in `em` disagreed with
        // the PDF at every size but 10pt.
        fontSize: pt(METRICS.headingPt),
        lineHeight: METRICS.leading * spacing,
        paddingBottom: pt(HEADING_RULE_GAP_PT),
        borderBottomWidth: pt(METRICS.headingRulePt),
      }}
      data-first-section={first ? "" : undefined}
    >
      {field?.ref && bind ? (
        <FieldText field={{ ...field, text: title }} bind={bind} name={`${title} section title`} />
      ) : (
        title
      )}
    </h2>
  );
}



export function blockGapPt(first: boolean): number {
  return first ? HEADING_SPACE_BELOW_PT : METRICS.parskipPt;
}









export interface BulletActions {
  add: () => void;
  remove: (index: number) => void;
  reorder: (from: number, to: number) => void;



  addLabel?: string;

  // Other "add" controls for the same entry ("+ headline"). They share this
  // row because it is chrome the entry already has: a row of their own under
  // every job would push the page-break line further off the content it marks.
  extra?: React.ReactNode;
}


















function BulletRow({
  id, index, item, bind, name, actions, finding,
}: {
  id: string;
  index: number;
  item: { runs: Run[]; ref: Ref; printable: boolean };
  bind: Bind;
  name: string;
  actions?: BulletActions;

  finding?: Finding;
}) {
  const {
    attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging,
  } = useSortable({ id });
  // dnd-kit hands its listeners back as a bare `Record<string, Function>`, so
  // splitting the set across two elements needs the signatures named here.
  const startDrag = listeners?.onPointerDown as React.PointerEventHandler<HTMLLIElement> | undefined;
  const dragKeys = listeners?.onKeyDown as React.KeyboardEventHandler<HTMLButtonElement> | undefined;
  // THE NOTE IS OPENED, NOT HOVERED. There is no hover on a phone, and `title`
  // is unreachable to a screen reader and to a thumb — so the marker is a
  // button and its note is a line of chrome under the row.
  const [noteOpen, setNoteOpen] = useState(false);
  return (
    <li
      ref={setNodeRef}
      style={{
        transform: CSS.Transform.toString(transform),
        transition,
        // `manipulation`, NOT `none`: the page is taller than a phone, so the
        // browser must keep the scroll. The TouchSensor's 220ms delay is what
        // separates a lift from a swipe, and it needs the events to arrive.
        touchAction: "manipulation",
      }}
      // THE WHOLE ROW IS THE HANDLE, which is the only honest answer to a
      // touch target on a page drawn at 0.44. Bullets sit about 7px apart on a
      // phone, so NO per-bullet control can be finger-sized without covering
      // its neighbour — the row, though, is as wide as the page. Long-press
      // anywhere on it to lift it; the ⠿ stays because a gesture nobody can
      // see is a gesture nobody finds, and it is still the keyboard's way in.
      //
      // A tap is not a drag: the pointer sensor wants 4px of movement and the
      // touch sensor 220ms, so clicking into the text still opens the editor.
      onPointerDown={actions ? startDrag : undefined}
      className={`relative ${isDragging ? "opacity-60" : ""}`}
      // A blank line is one the user has started, so it is on this surface and
      // not in the document.
      data-editor-chrome={item.printable ? undefined : ""}
    >
      <Editable
        value={bind.read(item.ref)}
        display={<RunText runs={item.runs} />}
        ariaLabel={name}
        multiline
        onChange={(next) => bind.write(item.ref, next)}
      />
      {finding && (
        <ChromeCluster side="left" top={0} className="flex items-start justify-end">
          <button
            type="button"
            onClick={() => setNoteOpen((open) => !open)}
            aria-expanded={noteOpen}
            aria-label={`${finding.label}: ${name}`}
            className="hit-target hit-auto w-[10px] text-center text-[8pt] font-bold leading-none text-flag hover:text-ink"
          >
            !
          </button>
        </ChromeCluster>
      )}
      {finding && noteOpen && (
        /* EDITOR CHROME. A note is a remark ABOUT the document, never a line
           in it — measured as content it would push the page break down by a
           row per weak bullet, which is precisely the resumes that have most
           of them. */
        <div
          data-editor-chrome=""
          className="border-l-2 border-flag-border bg-flag-soft px-2 py-1 text-[7pt] leading-snug text-ink-2"
        >
          <span className="font-semibold text-ink">{finding.label}</span>
          {finding.detail ? <span> — {finding.detail}</span> : null}
        </div>
      )}
      {actions && (
        <ChromeCluster side="right" top={0} className="flex items-start justify-between">
          <button
            type="button"
            ref={setActivatorNodeRef}
            {...attributes}
            // The POINTER activator is the row; this keeps the KEYBOARD one,
            // which has to live on something focusable. Spreading the whole
            // listener set here as well would arm the row twice for one press.
            onKeyDown={dragKeys}
            aria-label={`Reorder ${name}`}
            className="hit-target hit-auto w-[10px] cursor-grab text-center text-[8pt] leading-none text-ink-4 hover:text-pen active:cursor-grabbing"
          >
            ⠿
          </button>
          <button
            type="button"
            onClick={() => actions.remove(index)}
            aria-label={`Remove ${name}`}
            className="hit-target hit-auto w-[10px] text-center text-[8pt] leading-none text-ink-4 hover:text-stamp"
          >
            ×
          </button>
        </ChromeCluster>
      )}
    </li>
  );
}

export function BlockView({
  block, bind, first, bullets, findings,
}: {
  block: Block;
  bind: Bind;
  first: boolean;


  bullets?: BulletActions;


  findings?: Record<string, Finding>;
}) {
  const marginTop = pt(blockGapPt(first));

  if (block.kind === "para") {
    return (
      <p style={{ marginTop }}>
        <Editable
          value={bind.read(block.ref)}
          // The RUNS, not the raw field: a summary carrying `**nine years**`
          // reads as bold here exactly as it sets in the PDF, and edits as the
          // markup that produced it.
          display={<RunText runs={block.runs} />}
          placeholder="A short summary"
          ariaLabel={bind.label}
          multiline
          onChange={(next) => bind.write(block.ref, next)}
        />
      </p>
    );
  }

  if (block.kind === "skill") {
    return (
      <p style={{ marginTop }}>
        {/* NO COLON WITHOUT A LABEL. The PDF emits a bare list of skills for an
            unlabelled group; this printed ": Tableau, Looker". */}
        {block.label.text || block.label.ref ? (
          <>
            <span className="font-bold">
              <FieldText field={block.label} bind={bind} name={`${bind.label} label`} />
            </span>
            {block.label.text ? ": " : " "}
          </>
        ) : null}
        <FieldText field={block.items} bind={bind} name={`${bind.label} items`} multiline />
      </p>
    );
  }

  if (block.kind === "entry") {
    return (
      <div
        className="flex flex-wrap items-baseline justify-between gap-x-[0.8em]"
        style={{ marginTop }}
      >
        <span className="font-bold">
          {block.parts.map((part, index) => (
            <span key={index}>
              {index > 0 && part.text && joinParts(block.parts.slice(0, index)) ? (
                <span className="mx-[0.3em]">-</span>
              ) : null}
              <FieldText field={part} bind={bind} name={`${bind.label} ${partName(index, block.parts.length)}`} />
            </span>
          ))}
        </span>
        <span>
          <FieldText field={block.right} bind={bind} name={`${bind.label} dates`} />
        </span>
      </div>
    );
  }

  if (block.kind === "subtitle") {
    return (
      <div className="italic" style={{ marginTop }}>
        {block.parts.map((part, index) =>
          // AN EMPTY HEADLINE IS NOT A "-". A part with no text and no
          // placeholder printed the Editable's fallback dash after the
          // location, a glyph the PDF never sets. It is added from "+ headline".
          !part.text && !part.placeholder ? null : (
            <span key={index}>
              {index > 0 && part.text && joinParts(block.parts.slice(0, index)) ? (
                <span className="mx-[0.3em]">-</span>
              ) : null}
              <FieldText field={part} bind={bind} name={subtitlePartName(bind.label, part, index)} />
            </span>
          ),
        )}
      </div>
    );
  }

  // Bullets. `\topsep` inside the list top and bottom, nothing between items
  // (`\itemsep0pt \parsep0pt`), text indented by `\leftmargin1.5em`.
  //
  // A LIST THE PDF DOES NOT SET COSTS NOTHING HERE. An entry with no bullets
  // still gets a list, because that is what the "+ bullet" affordance hangs
  // off — but it emits no LaTeX, so its `\topsep` and its `\parskip` are not
  // the document's, and it is marked chrome with its spacing zeroed rather
  // than quietly adding 7pt per bullet-less job.
  //
  // THE LIST IS SORTABLE WHETHER OR NOT IT HAS ACTIONS. `useSortable` needs a
  // context to be in, so the wrapper is unconditional and the CONTROLS are
  // what appear and disappear — the alternative is a hook that is called on
  // one render and not the next.
  const ids = block.items.map((_, index) => `${block.ref.join(".")}:${index}`);
  return (
    <SortableList ids={ids} onReorder={(from, to) => bullets?.reorder(from, to)}>
      <ul
        className="list-disc"
        data-editor-chrome={block.printable ? undefined : ""}
        style={{
          marginTop: block.printable ? marginTop : 0,
          paddingTop: block.printable ? pt(METRICS.listTopsepPt) : 0,
          paddingBottom: block.printable ? pt(METRICS.listTopsepPt) : 0,
          paddingLeft: `${METRICS.listIndentEm}em`,
        }}
      >
        {block.items.map((item, index) => (
          <BulletRow
            key={ids[index]}
            id={ids[index]!}
            index={index}
            item={item}
            bind={bind}
            name={`${bind.label} bullet ${index + 1}`}
            actions={bullets}
            finding={findings?.[findingKey(item.ref)]}
          />
        ))}
        {bullets && (
          /* EDITOR CHROME, NOT DOCUMENT. `data-editor-chrome` is what the page
             measurement subtracts: these rows were being counted as resume
             content, ~100px of it, which is most of a page break's worth of
             error on a tightly fitted resume. */
          <li className="list-none" data-editor-chrome="">
            <button
              type="button"
              onClick={bullets.add}
              className="hit-target hit-auto text-meta text-pen underline underline-offset-2"
            >
              {bullets.addLabel ?? "+ bullet"}
            </button>
            {bullets.extra}
          </li>
        )}
      </ul>
    </SortableList>
  );
}


function subtitlePartName(label: string, part: Field, index: number): string {
  return part.ref?.[part.ref.length - 1] === "subtitle" ? `${label} headline` : `${label} detail ${index + 1}`;
}


// THE "+ headline" CONTROL, and the line it opens.
//
// Two pieces because they live in different places: the button goes wherever
// the caller has chrome to spare, the editor where the headline will print.
// The caller owns which one is open. The editor is chrome until something is
// written, so an abandoned "+ headline" leaves nothing in the document and
// nothing in the page measurement.
export function AddHeadlineButton({
  name, onOpen, className = "",
}: {
  name: string;
  onOpen: () => void;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      aria-label={`Add a headline under ${name}`}
      className={`hit-target hit-auto text-meta text-pen underline underline-offset-2 ${className}`}
    >
      + headline
    </button>
  );
}

export function PendingHeadline({
  name, onAdd, onClose,
}: {
  name: string;
  onAdd: (text: string) => void;
  onClose: () => void;
}) {
  return (
    <Editable
      value=""
      startEditing
      ariaLabel={`Headline under ${name}`}
      placeholder="Headline"
      onChange={(next) => {
        const clean = next.trim();
        if (clean) onAdd(clean);
      }}
      onClose={onClose}
    />
  );
}


function partName(index: number, total: number): string {
  if (total === 1) return "title";
  return index === 0 ? "title" : "organisation";
}
