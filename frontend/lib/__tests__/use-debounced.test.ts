import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import { renderHook, act } from "@testing-library/react";

import { useDebounced } from "@/lib/use-debounced";

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("useDebounced", () => {
  it("holds the first value until the delay has passed", () => {
    const { result, rerender } = renderHook(
      ({ value }) => useDebounced(value, 300),
      { initialProps: { value: "" } },
    );

    rerender({ value: "k" });
    expect(result.current).toBe("");

    act(() => void vi.advanceTimersByTime(299));
    expect(result.current).toBe("");

    act(() => void vi.advanceTimersByTime(1));
    expect(result.current).toBe("k");
  });

  it("settles once for a burst of keystrokes, on the last value", () => {
    // The whole point: an 18-character email must not be 18 query keys, and
    // the one query that does run must be for what the user actually typed.
    const { result, rerender } = renderHook(
      ({ value }) => useDebounced(value, 300),
      { initialProps: { value: "" } },
    );

    for (const value of ["s", "sa", "sam", "sam ", "sam r"]) {
      rerender({ value });
      act(() => void vi.advanceTimersByTime(50));
    }
    expect(result.current).toBe("");

    act(() => void vi.advanceTimersByTime(300));
    expect(result.current).toBe("sam r");
  });

  it("passes a cleared value through like any other", () => {
    const { result, rerender } = renderHook(
      ({ value }) => useDebounced(value, 300),
      { initialProps: { value: "sam r" } },
    );
    rerender({ value: "" });
    act(() => void vi.advanceTimersByTime(300));
    expect(result.current).toBe("");
  });
});
