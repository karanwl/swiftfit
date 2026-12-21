















export interface SkillGroup {
  label: string;
  items: string[];
}

export interface ExperienceEntry {
  title: string;
  company: string;
  location: string;
  dates: string;
  subtitle: string;
  bullets: string[];
}

export interface EducationEntry {
  degree: string;
  school: string;
  location: string;
  dates: string;
  bullets: string[];
}

export interface ProjectItem {
  title: string;
  subtitle: string;
  dates: string;
  bullets: string[];
}



export interface AdditionalSection {
  heading: string;
  items: ProjectItem[];
}

export interface ExtraSectionItem {
  heading: string;
  subheading: string;
  dates: string;
  bullets: string[];
}

export interface ExtraSection {
  key?: string;
  title: string;
  items: ExtraSectionItem[];
}

export interface ContactDetails {
  email: string;
  phone: string;
  location: string;
  links: string[];
}









export function contactDetails(value: unknown): ContactDetails {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const raw = value as Partial<ContactDetails>;
    return {
      email: String(raw.email ?? "").trim(),
      phone: String(raw.phone ?? "").trim(),
      location: String(raw.location ?? "").trim(),
      links: Array.isArray(raw.links) ? raw.links.map((link) => String(link).trim()).filter(Boolean) : [],
    };
  }
  const items = (Array.isArray(value) ? value : []).map((item) => String(item).trim()).filter(Boolean);
  return { email: items[0] ?? "", phone: "", location: items.slice(1).join(" · "), links: [] };
}

export interface ResumeDraft {
  name: string;
  target_title?: string;




  section_order_raw?: string[];
  contact: ContactDetails;
  summary: string;
  skills_section_title: string;
  skills: SkillGroup[];
  experience: ExperienceEntry[];
  education: EducationEntry[];
  certifications: string[];
  additional_sections: AdditionalSection[];
  extra_sections: ExtraSection[];
}

export function emptyResume(): ResumeDraft {
  return {
    name: "",
    contact: { email: "", phone: "", location: "", links: [] },
    summary: "",
    skills_section_title: "Technical Skills",
    skills: [],
    experience: [],
    education: [],
    certifications: [],
    additional_sections: [],
    extra_sections: [],
  };
}










// A DRAFT OFF A WIRE OR A DISK IS NOT A `ResumeDraft` YET, whatever the cast
// says. `loadDraft` reads `localStorage` — arbitrary bytes, written by a build
// that may predate half these fields, including under the pre-rename key it
// still migrates from — and handed the object straight to the canvas.
//
// The list fields are what makes that fatal rather than untidy: this module
// already writes `resume.extra_sections ?? []` in three places, but
// `resume-plan.ts` iterates the same field bare, so a draft missing it threw
// "extra_sections is not iterable" out of the render and took the whole free
// editor to a blank screen — no boundary, no message, and the person's own
// resume still sitting in storage.
//
// Normalising once at the boundary fixes every reader at once, which is the
// only version of this fix that stays fixed: guarding the two loops that
// happen to run today leaves the next one to be written unguarded.
export function normalizeDraft(value: Partial<ResumeDraft> | null | undefined): ResumeDraft {
  const base = emptyResume();
  if (!value) return base;
  const list = <T,>(candidate: unknown, fallback: T[]): T[] =>
    Array.isArray(candidate) ? (candidate as T[]) : fallback;
  return {
    ...base,
    ...value,
    contact: contactDetails(value.contact),
    skills: list(value.skills, base.skills),
    experience: list(value.experience, base.experience),
    education: list(value.education, base.education),
    certifications: list(value.certifications, base.certifications),
    additional_sections: list(value.additional_sections, base.additional_sections),
    extra_sections: list(value.extra_sections, base.extra_sections),
    // Present but not required, so it is normalised only when it is there:
    // `undefined` and "no raw order" mean the same thing to every reader.
    section_order_raw: Array.isArray(value.section_order_raw)
      ? value.section_order_raw
      : undefined,
  };
}

export function toSavePayload(resume: ResumeDraft): Record<string, unknown> {
  const { additional_sections, ...rest } = resume;
  // `?? []` because this shape comes off the wire, where the type is a claim
  // rather than a guarantee. The Tailor page calls this DURING RENDER to work
  // out whether an edit is still unsaved, so a run whose stored resume is
  // missing the field did not degrade — it threw, and Next replaced the whole
  // route with "This page couldn't load".
  const projects = (additional_sections ?? [])[0];
  if (!projects || projects.items.length === 0) return rest;
  return { ...rest, projects: { heading: projects.heading, items: projects.items } };
}

/* ------------------------------------------------- adding to the document */










export function emptyExperience(): ExperienceEntry {
  return { title: "", company: "", location: "", dates: "", subtitle: "", bullets: [] };
}

export function emptyEducation(): EducationEntry {
  return { degree: "", school: "", location: "", dates: "", bullets: [] };
}

export function emptyProject(): ProjectItem {
  return { title: "", subtitle: "", dates: "", bullets: [] };
}

export function emptyExtraItem(): ExtraSectionItem {
  return { heading: "", subheading: "", dates: "", bullets: [] };
}


export function extraSectionKey(title: string): string {
  const slug = String(title ?? "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return `extra:${slug || "section"}`;
}


export function missingSectionKeys(resume: ResumeDraft): string[] {
  const missing: string[] = [];
  if (!resume.summary?.trim()) missing.push("summary");
  if (!resume.experience?.length) missing.push("experience");
  if (!resume.skills?.length) missing.push("skills");
  if (!resume.additional_sections?.some((section) => section?.items?.length)) missing.push("projects");
  if (!resume.education?.length) missing.push("education");
  if (!resume.certifications?.length) missing.push("certifications");
  return missing;
}










export function addEntry(resume: ResumeDraft, sectionKey: string): ResumeDraft {
  if (sectionKey === "experience") {
    return { ...resume, experience: [emptyExperience(), ...(resume.experience ?? [])] };
  }
  if (sectionKey === "education") {
    return { ...resume, education: [...(resume.education ?? []), emptyEducation()] };
  }
  if (sectionKey === "certifications") {
    return { ...resume, certifications: [...(resume.certifications ?? []), ""] };
  }
  if (sectionKey === "skills") {
    return { ...resume, skills: [...(resume.skills ?? []), { label: "", items: [] }] };
  }
  if (sectionKey === "projects") {
    const sections = [...(resume.additional_sections ?? [])];
    const at = sections.findIndex((section) => section?.items);
    if (at < 0) {
      return { ...resume, additional_sections: [{ heading: "Projects", items: [emptyProject()] }] };
    }
    sections[at] = { ...sections[at]!, items: [...(sections[at]!.items ?? []), emptyProject()] };
    return { ...resume, additional_sections: sections };
  }
  if (sectionKey.startsWith("extra:")) {
    const sections = [...(resume.extra_sections ?? [])];
    const at = sections.findIndex((section) => section.key === sectionKey);
    if (at < 0) return resume;
    sections[at] = { ...sections[at]!, items: [...(sections[at]!.items ?? []), emptyExtraItem()] };
    return { ...resume, extra_sections: sections };
  }
  return resume;
}








export function addCustomSection(
  resume: ResumeDraft,
  title: string,
): { resume: ResumeDraft; key: string } {
  const clean = title.trim() || "New section";
  const existing = new Set((resume.extra_sections ?? []).map((section) => section.key));
  let key = extraSectionKey(clean);
  // Two sections named the same thing would collide on the key the backend
  // recomputes from the title, and the second would silently become the first.
  for (let suffix = 2; existing.has(key); suffix += 1) key = `${extraSectionKey(clean)}-${suffix}`;
  return {
    resume: {
      ...resume,
      extra_sections: [
        ...(resume.extra_sections ?? []),
        { key, title: clean, items: [emptyExtraItem()] },
      ],
    },
    key,
  };
}
