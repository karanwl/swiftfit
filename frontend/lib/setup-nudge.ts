"use client";

import { useSyncExternalStore } from "react";

/* THE SETUP REMINDER IS A NUDGE, AND A DISMISSED ONE STAYS DISMISSED.

   The shell's band told every partially set-up account "Setup is 2 of 6 done"
   on every page of every visit, with no way to put it down. That is a
   complaint, not a reminder — and for the account that had deliberately
   stopped after the resume step it was the same sentence on every login,
   forever.

   So the band is dismissible and the dismissal is remembered per ACCOUNT (not
   per page view or per session). It does not expire: a person who has already
   read it does not need to read it next week. Setup itself is never hidden —
   Settings carries "Set up your profile", and the wizard rail reaches every
   step — so putting the band down costs nothing but the nagging.

   `localStorage` rather than the server: this is a reading preference of this
   browser, like the theme, and it must survive sign-out. A person who signs in
   on a machine they have not used before sees the reminder once there, which
   is the only repeat that is still useful. */
const KEY = "swiftfit_setup_reminder_dismissed";

/* A browser is shared more often than it is thrown away — a family laptop, a
   work machine, a demo device signed into several accounts. The ids are kept
   as a short list so dismissing the band for one account cannot put it back
   for another. */
const KEEP = 12;

const listeners = new Set<() => void>();

function emit(): void {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Dismissing in one tab is dismissing it in the other tabs already open on
  // this browser — and signing in as somebody else in one of them is why the
  // key, not just the value, is worth watching.
  const onStorage = (event: StorageEvent) => {
    if (event.key === KEY) emit();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

function read(): string[] {
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

function write(ids: string[]): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(ids.slice(-KEEP)));
  } catch {
    /* Private mode can refuse the write. The band then comes back on the next
       visit — the exact failure this module exists to make rare, not one it
       can promise away. */
  }
}

export function setupReminderDismissed(userId: number | string | null | undefined): boolean {
  if (userId === null || userId === undefined) return false;
  return read().includes(String(userId));
}

export function dismissSetupReminder(userId: number | string | null | undefined): void {
  if (userId === null || userId === undefined) return;
  const id = String(userId);
  const ids = read();
  if (ids.includes(id)) return;
  write([...ids, id]);
  emit();
}

const getServerSnapshot = () => false;

/* THE BAND READS THIS ON MOUNT, NEVER DURING RENDER. `localStorage` does not
   exist on the server, and a value rendered from it would disagree with the
   server's copy — a hydration mismatch that blanks the page rather than
   showing or hiding a band. An external store is the same shape `lib/paywall`
   uses for the panel, and it is why dismissing here re-renders the band
   immediately without a second copy of the answer in component state. */
export function useSetupReminderDismissed(
  userId: number | string | null | undefined,
): boolean {
  return useSyncExternalStore(
    subscribe,
    () => setupReminderDismissed(userId),
    getServerSnapshot,
  );
}
