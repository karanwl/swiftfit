"use client";

import { useEffect, useState } from "react";

export type Theme = "light" | "dark";

export const THEME_KEY = "nexa-theme";















export function useTheme() {
  const [stored, setStored] = useState<Theme | null>(null);
  const [system, setSystem] = useState<Theme>("dark");

  useEffect(() => {
    try {
      const value = window.localStorage.getItem(THEME_KEY);
      if (value === "light" || value === "dark") setStored(value);
    } catch {
      // Safari private mode throws on localStorage. The OS setting still works.
    }
    const query = window.matchMedia("(prefers-color-scheme: light)");
    const read = () => setSystem(query.matches ? "light" : "dark");
    read();
    query.addEventListener("change", read);
    return () => query.removeEventListener("change", read);
  }, []);


  const theme: Theme = stored ?? system;

  function apply(next: Theme | null): void {
    setStored(next);
    try {
      if (next) window.localStorage.setItem(THEME_KEY, next);
      else window.localStorage.removeItem(THEME_KEY);
    } catch {
      // Non-persistent is still better than non-functional.
    }
    if (next) document.documentElement.dataset.theme = next;
    else delete document.documentElement.dataset.theme;
  }

  return { theme, stored, setTheme: apply };
}
