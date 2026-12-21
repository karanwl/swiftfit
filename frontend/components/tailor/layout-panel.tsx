"use client";

















export const PIN_KEYS = [
  "margin_vertical_in",
  "margin_horizontal_in",
  "font_size_pt",
  "line_spacing",
] as const;

export type PinKey = (typeof PIN_KEYS)[number];

export interface LayoutState {
  section_order: string[];
  hidden_sections: string[];
  margin_vertical_in: number;
  margin_horizontal_in: number;
  font_size_pt: number;
  line_spacing: number;




  pins?: Partial<Record<PinKey, number>>;


  fitted?: Partial<Record<PinKey, number>>;
}

function NumberSlider({
  label,
  value,
  min,
  max,
  step,
  suffix,
  pinned,
  fitted,
  onChange,
  onRelease,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  suffix: string;

  pinned?: boolean;


  fitted?: number;
  onChange: (value: number) => void;
  onRelease?: () => void;
}) {
  const format = (input: number) => input.toFixed(step < 1 ? 2 : 0) + suffix;
  // THE RESET IS ONLY OFFERED WHEN IT WOULD DO SOMETHING. A pin sitting on the
  // value the fitter would have chosen anyway has nothing to give back, and a
  // control that visibly does nothing when pressed is worse than no control.
  const releasable =
    pinned && onRelease && fitted !== undefined && Math.abs(fitted - value) > 1e-6;
  return (
    <div className="block text-meta">
      <label className="block">
        <span className="flex items-center justify-between text-ink-3">
          <span>{label}</span>
          <span className={pinned ? "tabular-nums font-medium text-ink-1" : "tabular-nums text-ink-2"}>
            {format(value)}
          </span>
        </span>
        <input
          type="range"
          min={min}
          max={max}
          step={step}
          value={value}
          onChange={(event) => onChange(Number(event.target.value))}
          className="mt-1 w-full"
        />
      </label>
      {releasable ? (
        <button
          type="button"
          onClick={onRelease}
          className="mt-0.5 text-meta text-ink-3 underline decoration-dotted underline-offset-2 hover:text-ink-1"
        >
          fitted {format(fitted)} — reset
        </button>
      ) : null}
    </div>
  );
}









export function PageMetrics<L extends {
  margin_vertical_in: number;
  margin_horizontal_in: number;
  font_size_pt: number;
  line_spacing: number;
  pins?: Partial<Record<PinKey, number>>;
  fitted?: Partial<Record<PinKey, number>>;
}>({ layout, onChange }: { layout: L; onChange: (next: L) => void }) {
  // MOVING A SLIDER PINS THAT ONE NUMBER — not the panel.
  //
  // The whole object used to be posted on every change, and the server read
  // any number it was sent as a deliberate choice, so dragging a section into
  // a new order froze the margins, the type size and the leading against every
  // future re-fit. A pin is per-field and the rest keeps adapting to the
  // document.
  const set = (key: PinKey, value: number) =>
    onChange({ ...layout, [key]: value, pins: { ...(layout.pins ?? {}), [key]: value } });

  // Giving one back: drop the pin and show the fitted value again. The server
  // re-derives it on the next save, and until then the panel must not keep
  // displaying a number nothing is holding.
  const release = (key: PinKey) => {
    const pins = { ...(layout.pins ?? {}) };
    delete pins[key];
    const fitted = layout.fitted?.[key];
    onChange({ ...layout, ...(fitted === undefined ? {} : { [key]: fitted }), pins });
  };

  return (
    // CONTAINER QUERIES, NOT VIEWPORT ONES, and the difference was a real
    // defect rather than a preference. `sm:`/`lg:` ask how wide the WINDOW
    // is; what this component needs to know is how wide its PARENT is. On
    // the tailored workspace the two agree — it sits in a full-width block
    // under the document — so four columns on a large screen was right by
    // accident. Dropped into the free editor's 18rem sidebar on the SAME
    // 1280px screen, `lg:` still fired and laid four sliders across 288px,
    // overlapping every label with its own value.
    <div className="@container">
      {/* Chosen to reproduce the OLD breakpoints' effective column widths
          rather than to look tidy: two columns once each is ~250px, four
          once each is ~215px. At those numbers a label and its value still
          sit on one line, which is the actual constraint. The tailored
          workspace's editor column is ~880px and keeps the four it had. */}
      <div className="grid gap-3 @lg:grid-cols-2 @3xl:grid-cols-4">
        <NumberSlider
          label="Top/bottom margin"
          value={layout.margin_vertical_in}
          min={0.3}
          max={0.5}
          step={0.05}
          suffix="in"
          pinned={layout.pins?.margin_vertical_in !== undefined}
          fitted={layout.fitted?.margin_vertical_in}
          onChange={(value) => set("margin_vertical_in", value)}
          onRelease={() => release("margin_vertical_in")}
        />
        <NumberSlider
          label="Left/right margin"
          value={layout.margin_horizontal_in}
          min={0.3}
          max={0.5}
          step={0.05}
          suffix="in"
          pinned={layout.pins?.margin_horizontal_in !== undefined}
          fitted={layout.fitted?.margin_horizontal_in}
          onChange={(value) => set("margin_horizontal_in", value)}
          onRelease={() => release("margin_horizontal_in")}
        />
        <NumberSlider
          label="Text size"
          value={layout.font_size_pt}
          // 9.5, matching the backend's MIN_FONT_SIZE_PT (owner's rule,
          // 2026-09-21) — this slider must not be able to ask the fitter for
          // a size it no longer considers readable.
          min={9.5}
          max={14}
          // QUARTER POINTS, because that is what the fitter emits. At 0.5 a
          // fitted 9.75pt was not on the grid, so the first nudge of this slider
          // jumped the document to a size nothing had chosen.
          step={0.25}
          suffix="pt"
          pinned={layout.pins?.font_size_pt !== undefined}
          fitted={layout.fitted?.font_size_pt}
          onChange={(value) => set("font_size_pt", value)}
          onRelease={() => release("font_size_pt")}
        />
        <NumberSlider
          label="Line spacing"
          value={layout.line_spacing}
          min={0.8}
          max={1.15}
          step={0.05}
          suffix="×"
          pinned={layout.pins?.line_spacing !== undefined}
          fitted={layout.fitted?.line_spacing}
          onChange={(value) => set("line_spacing", value)}
          onRelease={() => release("line_spacing")}
        />
      </div>
    </div>
  );
}
