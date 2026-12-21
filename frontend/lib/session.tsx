"use client";

import { createContext, useCallback, useContext, useMemo, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

// A LOCAL INSTALL HAS ONE ACCOUNT AND NO SIGN-IN. The server answers every
// request as that account (see the backend's app/auth.py), so "the session" is
// simply who `/api/auth/me` says we are. `unreachable` is the one failure that
// matters here: the SwiftFit server is not running.

export interface SessionUser {
  id: number;
  email: string;
  email_verified?: boolean;
  is_admin?: boolean;
}

interface SessionValue {
  user: SessionUser | null;
  loading: boolean;
  unreachable: boolean;
  refresh(): Promise<void>;
}

const SessionContext = createContext<SessionValue | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const meQuery = useQuery({
    queryKey: ["session"],
    queryFn: () => api<SessionUser>("/api/auth/me"),
    retry: 2,
    staleTime: 5 * 60_000,
  });

  const refresh = useCallback(async () => {
    await queryClient.invalidateQueries({ queryKey: ["session"] });
  }, [queryClient]);

  const value = useMemo<SessionValue>(
    () => ({
      user: meQuery.data ?? null,
      loading: meQuery.isPending,
      unreachable: meQuery.isError,
      refresh,
    }),
    [meQuery.data, meQuery.isPending, meQuery.isError, refresh],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession must be used inside <SessionProvider>");
  return value;
}
