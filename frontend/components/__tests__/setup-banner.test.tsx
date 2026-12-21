import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { SetupBanner } from "@/components/shell";

/* THE SETUP REMINDER IS A NUDGE, NOT A GATE.

   The complaint this file guards: the band sat above every page of every visit
   while setup was unfinished, saying the same sentence on login number one and
   login number ten, with no way to put it down. It is now dismissible, the
   dismissal is remembered per account, and it never appears for the brand-new
   account the root route is already walking into the wizard. */

let userId = 7;
vi.mock("@/lib/session", () => ({ useSession: () => ({ user: { id: userId } }) }));

let progress:
  | { complete: boolean; next_step: string; completed_count: number; total_steps: number }
  | undefined;

// The real `STEP_COPY` — the band's wording is part of what is being read — and
// only the hook replaced, because this file is about when the band is shown and
// not about what the endpoint returns.
vi.mock("@/lib/onboarding", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/onboarding")>()),
  useOnboardingStatus: () => ({ data: progress }),
}));

const PARTIAL = {
  complete: false,
  next_step: "titles",
  completed_count: 2,
  total_steps: 6,
};

function show(next = PARTIAL) {
  progress = next;
  return render(<SetupBanner />);
}

function finishLink() {
  return screen.queryByRole("link", { name: "Finish setup" });
}

beforeEach(() => {
  window.localStorage.clear();
  userId = 7;
});

describe("the setup reminder", () => {
  it("names the step still missing and links straight at it", () => {
    show();

    expect(screen.getByText(/2/)).toBeInTheDocument();
    expect(finishLink()).toHaveAttribute("href", "/welcome?step=titles");
  });

  it("stays dismissed on the next login, not just the next render", () => {
    // THE WHOLE POINT. Signing in again used to bring it back, which made
    // "reminder" mean "one per visit". Unmounting and rendering fresh is the
    // closest a unit test gets to a new session.
    const first = show();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss the setup reminder" }));
    expect(finishLink()).toBeNull();
    first.unmount();

    show();
    expect(finishLink()).toBeNull();
  });

  it("remembers the dismissal for the account that dismissed it, not the browser", () => {
    // A shared machine signed into two accounts: putting the band down on one
    // must not hide the reminder from the other, whose setup is also unfinished.
    const first = show();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss the setup reminder" }));
    first.unmount();

    userId = 8;
    show();
    expect(finishLink()).not.toBeNull();
  });

  it("says nothing to a brand-new account, which has the wizard in front of it", () => {
    show({ ...PARTIAL, completed_count: 0, next_step: "resume" });
    expect(finishLink()).toBeNull();
  });

  it("says nothing once setup is complete", () => {
    show({ ...PARTIAL, complete: true, completed_count: 6, next_step: "" });
    expect(finishLink()).toBeNull();
  });

  it("survives a corrupt stored value without throwing", () => {
    // `localStorage` is arbitrary bytes written by any build that came before.
    window.localStorage.setItem("swiftfit_setup_reminder_dismissed", "not json");

    show();
    expect(finishLink()).not.toBeNull();
  });
});
