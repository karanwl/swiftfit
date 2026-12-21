// WHAT AN ASSISTANT MAY DO, as the person sees it.
//
// The server speaks in permission strings (`resumes:write`). A person thinks in
// areas of the product and in two levels: looking, and changing. This module is
// that translation, and the only place the wording lives, so the summary chips,
// the edit grid and the checkbox labels can never disagree.
//
// THE PERMISSION STRINGS ARE NOT SHOWN, AND ARE NEVER INVENTED HERE. The list of
// what exists comes from the server (`available`); an area is shown only if the
// server offers at least one permission in it. A permission this file has no
// words for still appears, under its own name, rather than vanishing from the
// grid and silently staying granted.

export const ACCESS: Record<string, string> = {
  "profile:read": "Read your profile and preferences",
  "profile:write": "Change your resume and preferences",
  "jobs:read": "Read the jobs you have saved",
  "jobs:write": "Save jobs you share and edit them",
  "resumes:read": "Read tailored resumes and prompts",
  "resumes:write": "Tailor or revise resumes and prompts",
  "applications:read": "Read your applications",
  "applications:write": "Change application stages",
};

const AREAS: { id: string; label: string }[] = [
  { id: "profile", label: "Profile & resume" },
  { id: "jobs", label: "Saved jobs" },
  { id: "resumes", label: "Tailored resumes" },
  { id: "applications", label: "Applications" },
];

export interface AreaAccess {
  id: string;
  label: string;
  /** The permission that lets the assistant look, if the server offers one. */
  read?: string;
  /** The permission that lets it change things, if the server offers one. */
  write?: string;
}

/** The areas to show, each with the permissions the server offers in it. */
export function areasFor(available: string[]): AreaAccess[] {
  const known = new Set(AREAS.map((area) => area.id));
  const areas: AreaAccess[] = AREAS.map((area) => ({
    ...area,
    read: available.includes(`${area.id}:read`) ? `${area.id}:read` : undefined,
    write: available.includes(`${area.id}:write`) ? `${area.id}:write` : undefined,
  })).filter((area) => area.read || area.write);
  // Anything the server offers that has no area here still gets a row.
  for (const permission of available) {
    const area = permission.split(":")[0] ?? "";
    if (!known.has(area) && !areas.some((a) => a.read === permission || a.write === permission)) {
      areas.push({ id: permission, label: permission, read: permission });
    }
  }
  return areas;
}

/** "view", "change" or "view, change" for one area, or "" if nothing is on. */
export function levelsFor(area: AreaAccess, granted: string[]): string {
  const levels: string[] = [];
  if (area.read && granted.includes(area.read)) levels.push("view");
  if (area.write && granted.includes(area.write)) levels.push("change");
  return levels.join(", ");
}
