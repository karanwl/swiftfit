import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ProgressRail } from "@/components/onboarding/progress-rail";
import { STEP_ORDER, type OnboardingStatus, type StepId } from "@/lib/onboarding";

function status(done: StepId[], next: StepId | ""): OnboardingStatus {
  return {
    steps: STEP_ORDER.map((id) => ({ id, complete: done.includes(id) })),
    complete: next === "",
    next_step: next,
    completed_count: done.length,
    total_steps: STEP_ORDER.length,
    email_verified: true,
  };
}

function rail(done: StepId[], next: StepId | "", current: StepId, onSelect = vi.fn()) {
  render(<ProgressRail status={status(done, next)} current={current} onSelect={onSelect} />);
  return onSelect;
}

function stepButton(name: RegExp) {
  return screen.getByRole("button", { name });
}

describe("ProgressRail", () => {
  it("shows the whole journey up front", () => {
    rail([], "resume", "resume");

    for (const label of ["Resume", "Format"]) {
      expect(screen.getAllByText(label).length).toBeGreaterThan(0);
    }
    // The discovery steps are gone from lite.
    for (const label of ["Roles", "Location", "Ideal role", "First search"]) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
  });

  it("lets a finished step be reopened", () => {
    rail(["resume"], "resume_shape", "resume_shape");

    expect(stepButton(/^Resume/)).toBeEnabled();
  });

  it("navigates when a reachable step is clicked", () => {
    const onSelect = rail(["resume"], "resume_shape", "resume_shape");

    fireEvent.click(stepButton(/^Resume/));

    expect(onSelect).toHaveBeenCalledWith("resume");
  });

  it("does not offer a step that is not next yet", () => {
    rail([], "resume", "resume");

    expect(stepButton(/^Format/)).toBeDisabled();
  });

  it("states each step's state in text, not only in colour and a tick", () => {
    rail(["resume"], "resume_shape", "resume_shape");

    expect(stepButton(/^Resume: done/)).toBeInTheDocument();
    expect(stepButton(/^Format: current step/)).toBeInTheDocument();
  });

  it("marks the current step for assistive tech", () => {
    rail(["resume"], "resume_shape", "resume_shape");

    expect(stepButton(/^Format/)).toHaveAttribute("aria-current", "step");
  });

  it("reports position on the phone progress bar", () => {
    rail(["resume"], "resume_shape", "resume_shape");

    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", String(STEP_ORDER.indexOf("resume_shape") + 1));
    expect(bar).toHaveAttribute("aria-valuemax", String(STEP_ORDER.length));
  });

  it("renders before the status has loaded", () => {
    // The page paints one frame ahead of the query.
    render(<ProgressRail status={undefined} current="resume" onSelect={vi.fn()} />);

    expect(stepButton(/^Resume/)).toBeInTheDocument();
  });
});
