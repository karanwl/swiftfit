










import type { ReactNode } from "react";
import { ChevronRightIcon } from "./icons";

function cx(...parts: Array<string | false | null | undefined>) {
  return parts.filter(Boolean).join(" ");
}

/* ------------------------------------------------------------------- Panel */










export function Panel({
  label,
  actions,
  className,
  children,
}: {
  label?: string;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={cx("relative border border-rule bg-field", className)}>
      {(label || actions) && (
        <div className="absolute -top-2 right-3 left-3 flex items-center justify-between gap-3">
          {label ? (
            <span className="bg-stock px-1.5 font-display text-micro font-semibold tracking-widest text-ink-3 uppercase">
              {label}
            </span>
          ) : (
            <span />
          )}
          {actions && <span className="bg-stock px-1.5">{actions}</span>}
        </div>
      )}
      {children}
    </section>
  );
}

/* ----------------------------------------------------------------- Caption */














export function formatIssued(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return undefined;
  return date.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}



export function Caption({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return <span className={cx("caption block", className)}>{children}</span>;
}



export function FieldRow({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="min-w-0">
      <Caption>{label}</Caption>
      <p className="measured mt-0.5 truncate text-meta text-ink">{children}</p>
    </div>
  );
}

/* ------------------------------------------------------------ Page header */

export function PageHeader({
  title,
  description,
  actions,
  conditions,
  serial,
  issued,
  children,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;












  children?: ReactNode;



  conditions?: Array<{ label: string; value: ReactNode } | null | false>;







  serial?: string;
  issued?: string;
}) {
  const stated = (conditions ?? []).filter(Boolean) as Array<{
    label: string;
    value: ReactNode;
  }>;

  // A FLAT TOOLBAR, NOT A PANEL. The head used to be a bordered card with an
  // ornamental band, a title row, and a second row for its counts, which put
  // the first posting a third of the way down the screen. Now the title, the
  // counts and the primary action share one line and a hairline closes it, so
  // the list starts as high as it can. Orientation copy (`description`) is
  // dropped from the layout; nobody reads it twice.
  return (
    <header className="border-b border-rule pb-2">
      {(serial || issued) && (
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 pb-1">
          {serial && (
            <span className="caption">
              No. <span className="measured text-ink normal-case">{serial}</span>
            </span>
          )}
          {issued && (
            <span className="caption">
              Issued <span className="measured text-ink normal-case">{issued}</span>
            </span>
          )}
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1">
          <h1 className="font-display text-section font-semibold">{title}</h1>
          {description && <span className="sr-only">{description}</span>}
          {children}
        </div>
        {actions && (
          <div className="flex max-w-full shrink-0 flex-wrap items-center justify-end gap-tight">
            {actions}
          </div>
        )}
      </div>
      {stated.length > 0 && (
        <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 rounded-m bg-field-3 px-3 py-2 sm:grid-cols-4">
          {stated.map((item) => (
            <div key={item.label} className="min-w-0">
              <dt className="caption">{item.label}</dt>
              <dd className="measured mt-0.5 truncate text-meta text-ink">{item.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </header>
  );
}

export function Section({
  title,
  description,
  actions,
  children,
}: {
  title?: string;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="space-y-snug">
      {(title || actions) && (
        <div className="flex flex-wrap items-baseline justify-between gap-tight border-b border-rule pb-1.5">
          <div className="min-w-0">
            {title && <h2 className="font-display text-section">{title}</h2>}
            {description && (
              <p className="mt-0.5 max-w-prose text-meta text-ink-2">{description}</p>
            )}
          </div>
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}











export function Page({
  children,
  gap = "section",
}: {
  children: ReactNode;
  gap?: "section" | "snug";
}) {
  return <div className={gap === "snug" ? "space-y-snug" : "space-y-section"}>{children}</div>;
}

















export function Collapsible({
  title,
  summary,
  children,
  defaultOpen = false,
}: {
  title: string;
  summary?: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
}) {
  return (
    <details open={defaultOpen} className="group overflow-hidden rounded-l border border-rule bg-field">
      <summary
        className={cx(
          "flex cursor-pointer list-none items-center gap-snug px-4 py-2.5",
          "transition-colors duration-(--duration-fast) ease-(--ease-out-quart)",
          "hover:bg-field-2 focus-visible:outline-2 focus-visible:outline-offset-2",
          // Safari renders its own triangle on `summary` and ignores
          // `list-style: none`; this is the only selector that removes it.
          "[&::-webkit-details-marker]:hidden",
        )}
      >
        <span className="text-ink-3 transition-transform duration-(--duration-fast) ease-(--ease-out-quart) group-open:rotate-90">
          <ChevronRightIcon size={14} />
        </span>
        <span className="font-display text-section">{title}</span>
        {summary != null && (
          <span className="measured ml-auto text-right text-meta text-ink-3">{summary}</span>
        )}
      </summary>
      <div className="border-t border-rule px-4 py-4">{children}</div>
    </details>
  );
}

/* ----------------------------------------------------------------- States */










export function EmptyState({
  title,
  children,
  action,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="rounded-l border border-dashed border-rule-strong bg-field-2 px-6 py-14 text-center">
      <p className="font-display text-section">{title}</p>
      {children && (
        <p className="mx-auto mt-2 max-w-prose text-meta text-ink-2">{children}</p>
      )}
      {action && <div className="mt-4 flex justify-center gap-tight">{action}</div>}
    </div>
  );
}








export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cx("skeleton rounded-s", className)} />;
}



export function SkeletonList({ rows = 3 }: { rows?: number }) {
  return (
    // `aria-busy` on a live region, so a screen reader announces that content
    // is coming rather than reading out a stack of empty boxes.
    <div
      role="status"
      aria-busy
      aria-label="Loading"
      className="overflow-hidden rounded-l border border-rule bg-field"
    >
      {Array.from({ length: rows }, (_, i) => (
        <div
          key={i}
          className="flex items-center gap-4 border-b border-rule px-3 py-3 last:border-b-0"
        >
          <Skeleton className="h-3 w-8 shrink-0" />
          <div className="min-w-0 flex-1 space-y-1.5">
            <Skeleton className="h-3.5 w-2/5" />
            <Skeleton className="h-2.5 w-1/4" />
          </div>
          <Skeleton className="h-2 w-24 shrink-0" />
        </div>
      ))}
    </div>
  );
}



export function errorText(error: unknown, fallback = "Something went wrong."): string {
  return error instanceof Error && error.message ? error.message : fallback;
}
