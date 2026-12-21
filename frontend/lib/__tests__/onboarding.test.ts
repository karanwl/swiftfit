import { describe, expect, it, vi } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import {
  STEP_COPY,
  STEP_ORDER,
  isFirstRun,
  nextStepAfter,
  resolveStep,
  useParseResume,
  type OnboardingStatus,
} from "@/lib/onboarding";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ api }));

function harness() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) =>
    QueryClientProvider({ client, children });
  return { client, wrapper };
}

function status(overrides: Partial<OnboardingStatus> = {}): OnboardingStatus {
  return {
    steps: STEP_ORDER.map((id) => ({ id, complete: false })),
    complete: false,
    next_step: "resume",
    completed_count: 0,
    total_steps: STEP_ORDER.length,
    email_verified: true,
    ...overrides,
  };
}

describe("the steps", () => {
  it("start with the AI provider, because reading the resume needs one", () => {
    expect(STEP_ORDER).toEqual(["ai", "resume", "resume_shape"]);
  });

  it("have copy for every step, with a reason on each", () => {
    for (const id of STEP_ORDER) {
      expect(STEP_COPY[id].title).toBeTruthy();
      expect(STEP_COPY[id].why).toBeTruthy();
    }
  });
});

describe("which step the wizard shows", () => {
  it("opens on the first unfinished step, so a returning user resumes", () => {
    expect(resolveStep(status({ next_step: "resume_shape" }), null)).toBe("resume_shape");
  });

  it("lets an explicit step win, so a finished step can be revisited", () => {
    expect(resolveStep(status({ next_step: "resume_shape" }), "resume")).toBe("resume");
  });

  it("ignores a step id that is not one of ours, including the retired ones", () => {
    for (const retired of ["titles", "location", "ideal_role", "search", "nonsense"]) {
      expect(resolveStep(status({ next_step: "resume_shape" }), retired)).toBe("resume_shape");
    }
  });

  it("does not crash before the status has loaded", () => {
    expect(resolveStep(undefined, null)).toBe("ai");
  });
});

describe("after a step", () => {
  it("goes to the next unfinished step", () => {
    expect(nextStepAfter("resume", [])).toBe("resume_shape");
  });

  it("is finished after the last step, so the wizard can hand over to the app", () => {
    expect(nextStepAfter("resume_shape", ["ai", "resume"])).toBeNull();
    expect(nextStepAfter("resume", ["ai", "resume_shape"])).toBeNull();
    expect(nextStepAfter("ai", [])).toBe("resume");
  });
});

describe("first run", () => {
  it("is an install with no resume yet", () => {
    const withDone = (...done: string[]) =>
      status({
        steps: STEP_ORDER.map((id) => ({ id, complete: done.includes(id) })),
        completed_count: done.length,
      });
    expect(isFirstRun(status())).toBe(true);
    // A key from the environment completes the AI step before anyone has
    // seen the app; that is still a first run.
    expect(isFirstRun(withDone("ai"))).toBe(true);
    expect(isFirstRun(withDone("ai", "resume"))).toBe(false);
    expect(isFirstRun(status({ complete: true, completed_count: 3 }))).toBe(false);
    expect(isFirstRun(undefined)).toBe(false);
  });
});

describe("useParseResume", () => {
  it("refuses text too thin to be a resume without calling the server", async () => {
    api.mockReset();
    const { wrapper } = harness();
    const { result } = renderHook(() => useParseResume(), { wrapper });

    result.current.mutate("too short");

    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(api).not.toHaveBeenCalled();
  });
});
