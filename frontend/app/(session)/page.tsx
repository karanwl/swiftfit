"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import type { Route } from "next";
import { useSession } from "@/lib/session";
import { isFirstRun, useOnboardingStatus } from "@/lib/onboarding";
import { AuthGuard } from "@/components/auth-guard";

/** The front door: setup on the first run, the applications register after. */
export default function Home() {
  const router = useRouter();
  const { user } = useSession();
  const status = useOnboardingStatus(Boolean(user));

  useEffect(() => {
    if (!user || status.isPending) return;
    if (status.data && isFirstRun(status.data)) {
      router.replace(`/welcome?step=${status.data.next_step}` as Route);
      return;
    }
    router.replace("/applications" as Route);
  }, [user, status.isPending, status.data, router]);

  return <AuthGuard>{null}</AuthGuard>;
}
