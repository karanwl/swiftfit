import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, waitFor } from "@testing-library/react";
import Home from "@/app/(session)/page";

const replace = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push: vi.fn(), prefetch: vi.fn() }),
}));

let session: { user: unknown; loading: boolean; unreachable: boolean };
vi.mock("@/lib/session", () => ({ useSession: () => session }));

let status: {
  isPending: boolean;
  data?: {
    complete: boolean;
    next_step: string;
    completed_count?: number;
    steps?: { id: string; complete: boolean }[];
  };
};
// The real `isFirstRun`, with only the hook replaced: how a partially set-up
// account is treated is the subject of these tests.
vi.mock("@/lib/onboarding", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/onboarding")>()),
  useOnboardingStatus: () => status,
}));

function show(onboarding: typeof status = { isPending: false, data: { complete: true, next_step: "" } }) {
  session = { user: { id: 1 }, loading: false, unreachable: false };
  status = onboarding;
  return render(<Home />);
}

beforeEach(() => {
  replace.mockClear();
});

describe("the front door", () => {
  it("opens the applications register once setup is done", async () => {
    show();
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/applications"));
  });

  it("walks a first run into the setup wizard", async () => {
    show({
      isPending: false,
      data: {
        complete: false,
        next_step: "resume",
        completed_count: 1,
        steps: [{ id: "ai", complete: true }, { id: "resume", complete: false }, { id: "resume_shape", complete: false }],
      },
    });
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/welcome?step=resume"));
  });

  it("does not drag a partially set-up account back into the wizard", async () => {
    show({
      isPending: false,
      data: {
        complete: false,
        next_step: "resume_shape",
        completed_count: 2,
        steps: [{ id: "ai", complete: true }, { id: "resume", complete: true }, { id: "resume_shape", complete: false }],
      },
    });
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/applications"));
  });

  it("decides nothing until the setup status has loaded", async () => {
    show({ isPending: true });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(replace).not.toHaveBeenCalled();
  });
});
