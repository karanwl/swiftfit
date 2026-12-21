"use client";

import type { ReactNode } from "react";
import { ChevronDownIcon } from "@/components/ui/icons";































export function RegisterFold({
  title,
  summary,
  tone = "plain",
  open,
  children,
}: {
  title: string;
  summary?: ReactNode;
  tone?: "plain" | "quiet";
  //: Controlled open state when given; a `<details>` left to itself otherwise.
  open?: boolean;
  children: ReactNode;
}) {
  return (
    <details
      className={`group shrink-0 border border-rule ${tone === "quiet" ? "bg-field-2" : "bg-field"}`}
      open={open}
    >
      <summary className="hit-target hit-auto flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 text-meta text-ink-2 select-none [&::-webkit-details-marker]:hidden">
        <span className="flex min-w-0 items-baseline gap-2">
          <span className="truncate font-medium text-ink">{title}</span>
          {summary != null && <span className="truncate text-micro text-ink-3">{summary}</span>}
        </span>
        <span className="shrink-0 text-ink-4 transition-transform duration-(--duration-fast) group-open:rotate-180">
          <ChevronDownIcon size={14} />
        </span>
      </summary>
      {children}
    </details>
  );
}
