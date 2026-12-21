














import type { ButtonHTMLAttributes, ReactNode } from "react";

function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}

/* ------------------------------------------------------------------ Button */

type Variant = "primary" | "secondary" | "ghost" | "danger";
type Size = "sm" | "md";

const VARIANTS: Record<Variant, string> = {
  primary: "border border-pen bg-pen text-field hover:bg-pen-strong hover:border-pen-strong",
  secondary: "border border-rule-strong bg-field text-ink-2 hover:border-ink-3 hover:text-ink",
  ghost: "border border-transparent text-ink-2 hover:bg-field-2 hover:text-ink",
  danger: "border border-stamp-border bg-stamp-soft text-stamp hover:border-stamp",
};

const SIZES: Record<Size, string> = {
  sm: "h-8 gap-1.5 px-3 text-meta",
  md: "h-10 gap-2 px-4 text-meta",
};










export function buttonClass(
  variant: Variant = "secondary",
  size: Size = "md",
  className?: string,
): string {
  return cx(BUTTON_BASE, VARIANTS[variant], SIZES[size], className);
}

const BUTTON_BASE = cx(
  "hit-target inline-flex items-center justify-center rounded-s font-medium whitespace-nowrap",
  "transition-colors duration-(--duration-fast) ease-(--ease-out-quart)",
  "disabled:cursor-not-allowed disabled:opacity-45",
  // `aria-disabled` is the long-wait variant (see `busy`) and gets the same
  // clothes, since to a reader the two states are the same state.
  "aria-disabled:cursor-not-allowed aria-disabled:opacity-45",
);

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;


  loading?: boolean;
















  busy?: boolean;
}

export function Button({
  variant = "secondary",
  size = "md",
  loading = false,
  busy = false,
  disabled,
  className,
  children,
  onClick,
  ...rest
}: ButtonProps) {
  const working = loading || busy;
  return (
    <button
      type="button"
      disabled={disabled || loading}
      // `aria-busy` rather than only a changed label: a screen reader user is
      // told the control is working even when the label is an icon.
      aria-busy={working || undefined}
      aria-disabled={busy || undefined}
      // A control that is focusable but inert has to refuse the click itself —
      // there is no `disabled` attribute doing it here.
      onClick={busy ? undefined : onClick}
      className={buttonClass(variant, size, className)}
      {...rest}
    >
      {working && <Spinner />}
      {children}
    </button>
  );
}



function Spinner() {
  return (
    <span
      aria-hidden
      className="size-2.5 shrink-0 animate-spin border border-current border-t-transparent"
    />
  );
}

/* -------------------------------------------------------------------- Mark */

type Tone = "neutral" | "pass" | "pen" | "flag" | "stamp";

const TONES: Record<Tone, string> = {
  neutral: "border-rule bg-field-2 text-ink-3",
  pass: "border-pass-border bg-pass-soft text-pass",
  pen: "border-pen-border bg-pen-soft text-pen",
  flag: "border-flag-border bg-flag-soft text-flag",
  stamp: "border-stamp-border bg-stamp-soft text-stamp",
};









export function Mark({
  tone = "neutral",
  children,
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center border px-2 py-0.5 font-display text-micro font-semibold",
        "tracking-wide whitespace-nowrap",
        TONES[tone],
      )}
    >
      {children}
    </span>
  );
}

/* -------------------------------------------------------------------- Slip */








export function Slip({
  tone = "stamp",
  children,
}: {
  tone?: "stamp" | "pass" | "flag" | "pen";
  children: ReactNode;
}) {
  return (
    <p
      role={tone === "stamp" ? "alert" : undefined}
      className={cx("rounded-s border px-3.5 py-2.5 text-meta", TONES[tone as Tone])}
    >
      {children}
    </p>
  );
}

/* ------------------------------------------------------------------- Sheet */




export function Sheet({
  as: Tag = "div",
  className,
  children,
  ...rest
}: React.HTMLAttributes<HTMLElement> & { as?: "div" | "article" | "section" }) {
  return (
    <Tag className={cx("rounded-s border border-rule bg-field p-5", className)} {...rest}>
      {children}
    </Tag>
  );
}

/* -------------------------------------------------------------------- Tape */




export const CUT_OFF = 65;
























export function Grade({
  value,
  assayed = false,
  size = "md",
  delayMs,
}: {
  value: number;

  assayed?: boolean;
  size?: "sm" | "md";



  delayMs?: number;
}) {
  const clamped = Math.max(0, Math.min(100, value));
  const over = clamped >= CUT_OFF;
  const height = size === "sm" ? "h-1.5" : "h-2";

  return (
    <span className="flex items-center gap-2">
      <span
        className={cx("relative block w-full min-w-12 bg-grade-track sm:min-w-16", height)}
        aria-hidden
      >
        <span
          className={cx(
            "grade-draw absolute inset-y-0 left-0",
            over ? "bg-grade-over" : "bg-grade",
          )}
          style={{
            width: `${clamped}%`,
            animationDelay: delayMs ? `${delayMs}ms` : undefined,
            backgroundImage: assayed
              ? undefined
              : "repeating-linear-gradient(45deg, var(--color-hatch) 0 1.5px, transparent 1.5px 5px)",
          }}
        />
        {/* THE BUG. A reference marker riding the scale at the cut-off, drawn
            past the tape's own edges so it reads as sitting on top of the
            instrument rather than inside the reading. */}
        <span
          className="absolute inset-y-[-3px] w-0.5 bg-pen"
          style={{ left: `${CUT_OFF}%` }}
        />
      </span>
      <span
        className={cx(
          "measured shrink-0 tabular-nums",
          size === "sm" ? "text-micro" : "text-meta",
          over ? "font-medium text-pass" : "text-ink-2",
        )}
      >
        {Math.round(clamped)}
      </span>
      <span className="sr-only">
        {Math.round(clamped)} out of 100, {over ? "above" : "below"} the cut-off of {CUT_OFF},{" "}
        {assayed ? "fire-assayed against your profile" : "screened by similarity only"}
      </span>
    </span>
  );
}

/* ------------------------------------------------------------------ Readout */








export function Readout({
  label,
  value,
  unit,
  tone = "ink",
  size = "md",
}: {
  label: string;
  value: ReactNode;
  unit?: string;
  tone?: "ink" | "pass" | "flag" | "stamp" | "pen" | "target";
  size?: "sm" | "md" | "lg";
}) {
  const TONE: Record<string, string> = {
    ink: "text-ink",
    pass: "text-pass",
    flag: "text-flag",
    stamp: "text-stamp",
    pen: "text-pen",
    target: "text-target",
  };
  const SIZE: Record<string, string> = {
    sm: "text-meta",
    md: "text-section",
    lg: "text-title",
  };
  return (
    <div className="min-w-0">
      <span className="caption block truncate">{label}</span>
      <span className="mt-0.5 flex items-baseline gap-1">
        <span className={cx("measured tabular-nums leading-none", SIZE[size], TONE[tone])}>
          {value}
        </span>
        {unit && <span className="text-micro text-ink-3">{unit}</span>}
      </span>
    </div>
  );
}

/* ------------------------------------------------------------- Annunciator */










export function Annunciator({
  tone = "neutral",
  children,
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={cx(
        "inline-flex items-center gap-1.5 border px-2 py-0.5 font-display text-micro font-semibold tracking-wide uppercase whitespace-nowrap",
        TONES[tone],
      )}
    >
      {children}
    </span>
  );
}

/* ------------------------------------------------------------- ElementPlot */

export interface Elements {
  function?: number;
  domain?: number;
  level?: number;
  mode?: number;
}

const ELEMENT_AXES: Array<[keyof Elements, string, string]> = [
  ["function", "WRK", "Work"],
  ["domain", "IND", "Industry"],
  ["level", "LVL", "Level"],
  ["mode", "DAY", "Day to day"],
];



















export function ElementPlot({
  elements,
  size = "sm",
}: {
  elements: Elements;
  size?: "sm" | "md";
}) {
  const scored = ELEMENT_AXES.filter(([key]) => Number.isFinite(Number(elements[key])));
  if (scored.length === 0) return null;

  const trackH = size === "sm" ? 18 : 24;
  const barW = size === "sm" ? 5 : 7;

  return (
    <span
      className={cx("inline-flex items-end", size === "sm" ? "gap-1" : "gap-2.5")}
      role="img"
      aria-label={describeElements(elements)}
    >
      {scored.map(([key, code, label]) => {
        const raw = Number(elements[key]);
        const value = Math.max(0, Math.min(10, raw));
        const low = value < 5;
        return (
          <span
            key={key}
            className="flex flex-col items-center gap-0.5"
            title={`${label} ${value} of 10`}
          >
            <span
              aria-hidden
              className="relative block bg-grade-track"
              style={{ width: barW, height: trackH }}
            >
              <span
                className={cx("absolute inset-x-0 bottom-0", low ? "bg-flag" : "bg-grade-over")}
                style={{ height: `${value * 10}%` }}
              />
            </span>
            {/* THE CODE AND ITS READING, TOGETHER, AND THE SPACE TO SHOW BOTH.
                Labelling these was right and the first attempt at it was not:
                a three-letter code centred under a 7px bar is wider than its
                own column, so four of them ran together as "WRKINDLVLDAY" —
                unreadable on screen and worse when the row is copied, where
                the columns collapse to nothing at all. The column is now sized
                by the LABEL rather than by the bar, and it carries the number
                as well, because a bar you cannot read a value off is a picture
                and not a gauge. */}
            {size === "md" && (
              <span className="caption whitespace-nowrap text-micro leading-none">
                {code} {value}
              </span>
            )}
          </span>
        );
      })}
    </span>
  );
}



export function describeElements(elements: Elements): string {
  return ELEMENT_AXES.filter(([key]) => Number.isFinite(Number(elements[key])))
    .map(([key, , label]) => `${label} ${Number(elements[key])} of 10`)
    .join(", ");
}



export function weakestElement(elements: Elements): [string, number] | null {
  return ELEMENT_AXES.filter(([key]) => Number.isFinite(Number(elements[key]))).reduce<
    [string, number] | null
  >((worst, [key, , label]) => {
    const value = Number(elements[key]);
    return worst === null || value < worst[1] ? [label, value] : worst;
  }, null);
}

/* --------------------------------------------------------------- Histogram */













export function Histogram({
  values,
  height = 44,
}: {
  values: number[];
  height?: number;
}) {
  if (values.length === 0) return null;
  const buckets = new Array(10).fill(0);
  for (const v of values) {
    const i = Math.max(0, Math.min(9, Math.floor(Math.max(0, Math.min(100, v)) / 10)));
    buckets[i] += 1;
  }
  const peak = Math.max(...buckets, 1);

  return (
    <div className="relative" style={{ height }} role="img" aria-label={
      `Distribution of ${values.length} grades across ten bands; ` +
      `${values.filter((v) => v >= CUT_OFF).length} at or above the cut-off of ${CUT_OFF}.`
    }>
      <div aria-hidden className="flex h-full items-end gap-px">
        {buckets.map((count, i) => {
          // Lower bound, not upper: a band counts as cleared only when
          // EVERYTHING in it cleared. Using the upper bound painted the 60-70
          // band green on the strength of its top five points, which overstates
          // the result in the one place a user is counting.
          const over = i * 10 >= CUT_OFF;
          return (
            <span
              key={i}
              className={cx("flex-1", over ? "bg-grade-over" : "bg-grade")}
              style={{ height: `${Math.max(count === 0 ? 0 : 6, (count / peak) * 100)}%` }}
            />
          );
        })}
      </div>
      {/* The cut-off, through the distribution at its real position. */}
      <span
        aria-hidden
        className="absolute inset-y-[-2px] w-0.5 bg-pen"
        style={{ left: `${CUT_OFF}%` }}
      />
    </div>
  );
}

/* ------------------------------------------------------------------- Stamp */














export function Stamp({
  children,
  animate = false,
}: {
  children: ReactNode;
  animate?: boolean;
}) {
  return (
    <span
      className={cx(
        "inline-flex items-center gap-2 border border-pass-border bg-pass-soft px-3 py-1.5 text-pass",
        "font-display text-micro font-semibold tracking-widest uppercase",
        animate && "stamp-press",
      )}
    >
      <span aria-hidden className="size-1.5 shrink-0 bg-pass" />
      {children}
    </span>
  );
}
