import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { AuthGuard } from "@/components/auth-guard";

let session: { user: unknown; loading: boolean; unreachable: boolean };
vi.mock("@/lib/session", () => ({ useSession: () => session }));

function show(over: Partial<typeof session> = {}) {
  session = { user: { id: 1 }, loading: false, unreachable: false, ...over };
  return render(
    <AuthGuard>
      <p>the app</p>
    </AuthGuard>,
  );
}

describe("the local gate", () => {
  it("renders the app once the server has answered", () => {
    show();
    expect(screen.getByText("the app")).toBeInTheDocument();
  });

  it("renders nothing while the server is still being asked", () => {
    show({ user: null, loading: true });
    expect(screen.queryByText("the app")).not.toBeInTheDocument();
  });

  it("says plainly when the server cannot be reached", () => {
    show({ user: null, unreachable: true });
    expect(screen.getByRole("heading", { name: /can.t reach swiftfit/i })).toBeInTheDocument();
    expect(screen.queryByText("the app")).not.toBeInTheDocument();
  });
});
