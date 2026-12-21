/** Address helpers for URLs that came from outside this app. */

/**
 * The value if it is a real http(s) URL, otherwise "".
 *
 * CORPUS URLS ARE UNTRUSTED. They are scraped from ATS APIs and aggregator
 * rows, and nothing upstream narrows the scheme: `job_identity.canonical_job_url`
 * explicitly passes a non-http value through unchanged rather than rejecting
 * it, so a posting can genuinely carry `javascript:alert(1)`. Putting that in
 * an `href` is script execution on click, in the reader's session.
 *
 * A SCHEME ALLOWLIST, not a blocklist. `javascript:` is the obvious one and
 * `data:` and `vbscript:` are the ones a blocklist forgets — and browsers
 * tolerate leading control characters and mixed case in a scheme, which is why
 * this parses rather than pattern-matches.
 *
 * Returns "" rather than throwing so callers can fall back to their own page:
 * a row still has to lead somewhere.
 */
export function httpUrl(value: string | null | undefined): string {
  const text = String(value ?? "").trim();
  if (!text) return "";
  try {
    // Relative inputs would resolve against the current page and come back
    // http(s) — a base makes the parse total, and the scheme check below is
    // what actually decides. `URL` throws on genuinely unparseable input.
    const parsed = new URL(text);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? text : "";
  } catch {
    return "";
  }
}
