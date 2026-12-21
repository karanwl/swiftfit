"use client";

import { useSyncExternalStore } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

/* UPDATES. The desktop app cannot replace itself (the builds are unsigned), so
   it notices a newer GitHub release and links to it. The server does the
   check and caches it for hours; this only reads the answer. */

export interface AppVersion {
  current: string;
  enabled: boolean;
  /** Switched off with SWIFTFIT_UPDATE_CHECK=0; Settings cannot turn it back on. */
  locked_off: boolean;
  latest: string | null;
  url: string;
  update_available: boolean;
}

const KEY = ["app-version"] as const;

export function useAppVersion() {
  return useQuery({
    queryKey: KEY,
    queryFn: () => api<AppVersion>("/api/app/version"),
    staleTime: 60 * 60 * 1000,
    retry: false,
  });
}

export function useSetUpdateCheck() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (enabled: boolean) => api<AppVersion>("/api/app/update-check", { method: "PUT", body: { enabled } }),
    onSuccess: (next) => client.setQueryData(KEY, next),
  });
}

/* A dismissed notice stays dismissed FOR THAT VERSION only: the next release
   is news again. localStorage, like the setup reminder: a reading preference
   of this browser. */
const DISMISSED = "swiftfit_update_dismissed";
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === DISMISSED) listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

function readDismissed(): string {
  try {
    return window.localStorage.getItem(DISMISSED) ?? "";
  } catch {
    return "";
  }
}

export function dismissUpdate(version: string): void {
  try {
    window.localStorage.setItem(DISMISSED, version);
  } catch {
    /* Private mode: the notice comes back next visit. */
  }
  for (const listener of listeners) listener();
}

export function useDismissedUpdate(): string {
  return useSyncExternalStore(subscribe, readDismissed, () => "");
}
