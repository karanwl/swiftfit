/**
 * What a downloaded resume is called: `Resume_{FirstName}_{Company}_{Role}.{ext}`.
 *
 * THE ROLE PART COMES FROM THE SERVER (`file_role` on each run), already
 * shortened and made unique across the person's applications - a qualifier
 * such as `_Bramalea` or a `_v2` where two would otherwise share a name. Only
 * the server can see the other applications, so this file never derives it.
 *
 * Twenty applications produce twenty files in one downloads folder, and
 * "resume (7).pdf" identifies none of them. A long employer name becomes its
 * initials rather than a truncation, because the point is that the company
 * stays RECOGNISABLE - "Computer Methods International" is CMI, not
 * "ComputerMethodsInte".
 *
 * THIS DUPLICATES `app/resume_tailor/filenames.py`, deliberately. The browser's
 * `link.download` overrides whatever Content-Disposition says, and two of the
 * four download paths never see a response header at all: a locked run
 * compiles its PDF in the browser, and the free editor holds its document
 * there with no account behind it. A server-only rule would be silently
 * ignored on exactly those paths. Both sides are pinned to the same cases by
 * tests; change them together.
 */

const LEGAL_SUFFIXES = new Set([
  "inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
  "plc", "gmbh", "ag", "nv", "bv", "sa", "sas", "srl", "spa", "pty", "llp",
  "lp", "group", "holdings",
]);

// Skipped as INITIALS, not dropped from the written-out name: "Bank of
// Montreal" reads as itself, while "BankMontreal" names nothing.
const SKIP_WORDS = new Set(["of", "and", "the", "for", "de", "du", "des", "la", "le"]);

const JOINED_MAX = 20;

function words(value: string): string[] {
  const folded = (value ?? "")
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    // Periods and apostrophes close up rather than splitting a word in two:
    // "S.A." must become "SA" to read as a suffix, and splitting on the
    // apostrophe would offer "O" as O'Brien's first name.
    .replace(/[.'’](?=[A-Za-z])|(?<=[A-Za-z])[.'’]/g, "");
  return folded.split(/[^0-9A-Za-z]+/).filter(Boolean);
}

export function shortCompany(company: string): string {
  const parts = words(company);
  while (parts.length && LEGAL_SUFFIXES.has((parts.at(-1) ?? "").toLowerCase())) parts.pop();
  if (!parts.length) return "";
  const significant = parts.filter((w) => !SKIP_WORDS.has(w.toLowerCase()));
  const ranked = significant.length ? significant : parts;
  const first = ranked[0] ?? "";
  if (ranked.length === 1) return first.slice(0, JOINED_MAX);
  const joined = parts.join("");
  if (joined.length <= JOINED_MAX) return joined;
  const acronym = ranked.map((w) => w.charAt(0)).join("").toUpperCase();
  return acronym.length >= 2 ? acronym : first.slice(0, JOINED_MAX);
}

export function firstName(fullName: string): string {
  const parts = words(fullName);
  return (parts[0] ?? "").slice(0, JOINED_MAX);
}

/** Every part is optional; the stem never collapses to a stray underscore. */
export function resumeFileName(
  fullName: string,
  company: string,
  extension: string,
  role = "",
): string {
  const rolePart = (role ?? "").replace(/[^0-9A-Za-z_]+/g, "");
  const parts = ["Resume", firstName(fullName), shortCompany(company), rolePart].filter(Boolean);
  const ext = (extension ?? "").replace(/[^0-9A-Za-z]+/g, "").toLowerCase() || "pdf";
  return `${parts.join("_")}.${ext}`;
}
