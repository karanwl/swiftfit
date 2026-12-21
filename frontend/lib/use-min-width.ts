"use client";

import { useSyncExternalStore } from "react";

/**
 * True while the viewport is at least `px` wide. Decided in JS rather than by
 * hiding one of two renders in CSS, so only one copy of a view ever exists in
 * the DOM and nothing is fetched for a view that is not on screen.
 *
 * Server and first client render report false (the narrow layout), which is
 * what a phone shows anyway; a wide screen switches once it has hydrated.
 */
export function useMinWidth(px: number): boolean {
  const query = `(min-width: ${px}px)`;
  return useSyncExternalStore(
    (notify) => {
      if (typeof window === "undefined" || !window.matchMedia) return () => {};
      const list = window.matchMedia(query);
      list.addEventListener("change", notify);
      return () => list.removeEventListener("change", notify);
    },
    () => (typeof window !== "undefined" && window.matchMedia ? window.matchMedia(query).matches : false),
    () => false,
  );
}
