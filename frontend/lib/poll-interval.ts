




















export const POLL_FAST_MS = 1_500;
export const POLL_MEDIUM_MS = 3_000;
export const POLL_SLOW_MS = 6_000;

const FAST_UNTIL_MS = 15_000;
const MEDIUM_UNTIL_MS = 60_000;


export function pollInterval(startedAt: number, now: number = Date.now()): number {
  const elapsed = now - startedAt;
  if (elapsed < FAST_UNTIL_MS) return POLL_FAST_MS;
  if (elapsed < MEDIUM_UNTIL_MS) return POLL_MEDIUM_MS;
  return POLL_SLOW_MS;
}
