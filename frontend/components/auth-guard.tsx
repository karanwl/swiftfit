"use client";

import { useSession } from "@/lib/session";

/** Renders the app once the local server has answered, and says so plainly
 *  when it cannot be reached. There is no sign-in to redirect to. */
export function AuthGuard({ children }: { children: React.ReactNode }) {
  const { user, loading, unreachable } = useSession();

  if (unreachable) {
    return (
      <div className="mx-auto max-w-lg p-8 text-center">
        <h1 className="font-display text-title">Can&apos;t reach SwiftFit</h1>
        <p className="mt-2 text-meta text-ink-2">
          The SwiftFit server isn&apos;t answering. If you closed it, start SwiftFit again, then
          reload this page.
        </p>
      </div>
    );
  }
  if (loading || !user) return null;
  return <>{children}</>;
}
