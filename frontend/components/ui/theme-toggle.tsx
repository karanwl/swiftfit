"use client";

import { useTheme } from "@/lib/theme";














export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const next = theme === "dark" ? "light" : "dark";

  return (
    <button
      type="button"
      onClick={() => setTheme(next)}
      className="hit-target hit-auto shrink-0 border border-rule bg-field-2 px-2 py-1 text-meta text-ink-2 transition-colors duration-(--duration-fast) hover:border-rule-strong hover:text-ink"
      title={`Switch to ${next} panel`}
      aria-label={`Switch to ${next} panel`}
    >
      <span className="caption block" suppressHydrationWarning>
        {theme === "dark" ? "Dark" : "Light"}
      </span>
    </button>
  );
}
