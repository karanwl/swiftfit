




















import type { ResumeDraft } from "@/lib/resume-draft";


export type Ref = (string | number)[];

export interface Field {
  text: string;
  ref: Ref | null;
  placeholder: string;
}

export interface Run {
  text: string;
  bold: boolean;
}





export type Block = { printable: boolean } & (
  | { kind: "para"; runs: Run[]; ref: Ref }
  | { kind: "skill"; label: Field; items: Field }
  | { kind: "entry"; parts: Field[]; right: Field }
  | { kind: "subtitle"; parts: Field[] }
  | { kind: "bullets"; ref: Ref; items: { runs: Run[]; ref: Ref; printable: boolean }[] }
);



export interface Group {
  ref: Ref | null;



  printable: boolean;
  blocks: Block[];
}

export interface Section {
  key: string;
  title: string;
  title_ref: Ref | null;
  hidden: boolean;
  groups: Group[];
}

export interface DocumentPlan {
  header: { name: Field; headline: Field; contact: Field } | null;
  sections: Section[];
}


export const CONTACT_SEPARATOR = " · ";

const DASH_SUBSTITUTIONS: [string, string][] = [
  [" — ", " - "],
  [" – ", " - "],
  ["-", "-"],
  ["–", "-"],
];

const BOLD_MARKER = /\*\*([^*\n]{1,80}?)\*\*/g;


export function displayText(value: unknown): string {
  let text = String(value ?? "").trim();
  for (const [from, to] of DASH_SUBSTITUTIONS) text = text.split(from).join(to);
  return text;
}








export function richRuns(value: unknown): Run[] {
  const text = displayText(value);
  const runs: Run[] = [];
  let cursor = 0;
  BOLD_MARKER.lastIndex = 0;
  for (let match = BOLD_MARKER.exec(text); match; match = BOLD_MARKER.exec(text)) {
    if (match.index > cursor) {
      runs.push({ text: text.slice(cursor, match.index).split("**").join(""), bold: false });
    }
    runs.push({ text: match[1]!, bold: true });
    cursor = match.index + match[0].length;
  }
  if (cursor < text.length) {
    runs.push({ text: text.slice(cursor).split("**").join(""), bold: false });
  }
  const live = runs.filter((run) => run.text);
  if (live.length) return live;
  return text ? [{ text: "", bold: false }] : [];
}

function field(text: unknown, ref: Ref | null = null, placeholder = ""): Field {
  return { text: displayText(text), ref, placeholder };
}








export function joinParts(parts: Field[], joiner = " - "): string {
  return parts.filter((part) => part.text).map((part) => part.text).join(joiner);
}












function bulletsBlock(
  items: string[] | undefined,
  refBase: Ref,
  keepEmpty = false,
): Block | null {
  if ((!items || !items.length) && !keepEmpty) return null;
  const entries = (items ?? []).map((value, index) => ({
    runs: richRuns(value),
    ref: [...refBase, index] as Ref,
    printable: Boolean(displayText(value)),
  }));
  // The LIST's own path: an entry with no bullets yet has no first item to
  // read it off, and that is the case where the editor needs it.
  return { kind: "bullets", ref: refBase, items: entries, printable: entries.some((e) => e.printable) };
}








function datedEntryGroup(
  ref: Ref,
  titleParts: Field[],
  dates: Field,
  subtitleParts: Field[],
  bullets: string[] | undefined,
  bulletsRef: Ref,
): Group {
  const blocks: Block[] = [];
  if (joinParts(titleParts) || dates.text) {
    blocks.push({ kind: "entry", parts: titleParts, right: dates, printable: true });
  }
  if (joinParts(subtitleParts)) {
    blocks.push({ kind: "subtitle", parts: subtitleParts, printable: true });
  }
  const bulletBlock = bulletsBlock(bullets, bulletsRef, true);
  if (bulletBlock) blocks.push(bulletBlock);
  if (blocks.some((block) => block.printable)) return { ref, printable: true, blocks };
  return {
    ref,
    printable: false,
    blocks: blocks.length
      ? blocks
      : [{ kind: "entry", parts: titleParts, right: dates, printable: false }],
  };
}

export const SECTION_KEYS = [
  "summary", "experience", "skills", "projects", "education", "certifications",
] as const;

export const SECTION_LABELS: Record<string, string> = {
  summary: "Professional Summary",
  experience: "Work Experience",
  skills: "Technical Skills",
  projects: "Projects",
  education: "Education",
  certifications: "Certifications",
};

const SECTION_ALIASES: Record<string, string> = {
  "professional summary": "summary",
  "work experience": "experience",
  employment: "experience",
  "technical skills": "skills",
  certification: "certifications",
  licenses: "certifications",
};

function slugify(title: string): string {
  return String(title ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "section";
}










function buildSection(key: string, resume: ResumeDraft): Omit<Section, "hidden"> | null {
  if (key === "summary") {
    const text = displayText(resume.summary);
    if (!text) return null;
    return {
      key,
      title: SECTION_LABELS.summary!,
      title_ref: null,
      groups: [{ ref: null, printable: true, blocks: [{ kind: "para", runs: richRuns(text), ref: ["summary"], printable: true }] }],
    };
  }

  if (key === "skills") {
    const groups: Group[] = [];
    resume.skills.forEach((group, index) => {
      // KEEP THE EMPTY ONE. "+ skill group" writes {label: "", items: []}, and
      // dropping it here made that button do nothing visible.
      const items = (group.items ?? []).map(displayText).filter(Boolean);
      groups.push({
        ref: ["skills", index],
        printable: Boolean(items.length),
        blocks: [{
          kind: "skill",
          printable: Boolean(items.length),
          label: field(group.label, ["skills", index, "label"], "Group"),
          items: field(items.join(", "), ["skills", index, "items"], "comma, separated, skills"),
        }],
      });
    });
    if (!groups.length) return null;
    return {
      key,
      title: displayText(resume.skills_section_title) || SECTION_LABELS.skills!,
      title_ref: ["skills_section_title"],
      groups,
    };
  }

  if (key === "experience") {
    const groups: Group[] = [];
    resume.experience.forEach((item, index) => {
      const group = datedEntryGroup(
        ["experience", index],
        [
          field(item.title, ["experience", index, "title"], "Title"),
          field(item.company, ["experience", index, "company"], "Company"),
        ],
        field(item.dates, ["experience", index, "dates"], "Dates"),
        [
          field(item.location, ["experience", index, "location"], "Location"),
          field(item.subtitle, ["experience", index, "subtitle"], ""),
        ],
        item.bullets,
        ["experience", index, "bullets"],
      );
      groups.push(group);
    });
    if (!groups.length) return null;
    return { key, title: SECTION_LABELS.experience!, title_ref: null, groups };
  }

  if (key === "education") {
    const groups: Group[] = [];
    resume.education.forEach((item, index) => {
      const group = datedEntryGroup(
        ["education", index],
        [
          field(item.degree, ["education", index, "degree"], "Degree"),
          field(item.school, ["education", index, "school"], "School"),
        ],
        field(item.dates, ["education", index, "dates"], "Dates"),
        [field(item.location, ["education", index, "location"], "Location")],
        item.bullets,
        ["education", index, "bullets"],
      );
      groups.push(group);
    });
    if (!groups.length) return null;
    return { key, title: SECTION_LABELS.education!, title_ref: null, groups };
  }

  if (key === "certifications") {
    const block = bulletsBlock(resume.certifications, ["certifications"]);
    if (!block) return null;
    return {
      key,
      title: SECTION_LABELS.certifications!,
      title_ref: null,
      // ONE group: this is a single itemize, and its `\topsep` is charged once
      // around the whole list rather than per line.
      groups: [{ ref: null, printable: true, blocks: [block] }],
    };
  }

  if (key === "projects") {
    // The renderer treats Projects as one section even though the field is a
    // list, and it takes the HEADING from the resume — a model that calls them
    // "Selected Projects" gets that in the PDF. This file's predecessor
    // hardcoded "Projects", so the two documents disagreed about a section
    // title set in 12pt bold capitals at the top of a band.
    const position = resume.additional_sections.findIndex((item) => item && item.items.length);
    if (position < 0) return null;
    const section = resume.additional_sections[position]!;
    const groups: Group[] = [];
    section.items.forEach((item, index) => {
      const base: Ref = ["additional_sections", position, "items", index];
      const group = datedEntryGroup(
        base,
        [field(item.title, [...base, "title"], "Project")],
        field(item.dates, [...base, "dates"], "Dates"),
        [field(item.subtitle, [...base, "subtitle"], "")],
        item.bullets,
        [...base, "bullets"],
      );
      groups.push(group);
    });
    if (!groups.length) return null;
    return {
      key,
      title: displayText(section.heading) || SECTION_LABELS.projects!,
      title_ref: ["additional_sections", position, "heading"],
      groups,
    };
  }

  if (key.startsWith("extra:")) {
    const position = resume.extra_sections.findIndex((section) => section.key === key);
    if (position < 0) return null;
    const section = resume.extra_sections[position]!;
    const groups: Group[] = [];
    section.items.forEach((item, index) => {
      const base: Ref = ["extra_sections", position, "items", index];
      const group = datedEntryGroup(
        base,
        [field(item.heading, [...base, "heading"], "")],
        field(item.dates, [...base, "dates"], "Dates"),
        [field(item.subheading, [...base, "subheading"], "")],
        item.bullets,
        [...base, "bullets"],
      );
      groups.push(group);
    });
    if (!groups.length) return null;
    return {
      key,
      title: displayText(section.title),
      title_ref: ["extra_sections", position, "title"],
      groups,
    };
  }
  return null;
}









export function resolveSectionOrder(resume: ResumeDraft): string[] {
  const extraBySlug = new Map<string, string>();
  for (const section of resume.extra_sections) {
    if (section.key) extraBySlug.set(section.key.replace(/^extra:/, ""), section.key);
  }
  const raw = resume.section_order_raw ?? [];
  const order: string[] = [];
  for (const entry of raw) {
    const lowered = String(entry ?? "").toLowerCase().trim();
    let key: string | undefined = (SECTION_KEYS as readonly string[]).includes(lowered)
      ? lowered
      : SECTION_ALIASES[lowered];
    if (!key) key = extraBySlug.get(slugify(entry));
    if (key && !order.includes(key)) order.push(key);
  }
  for (const key of SECTION_KEYS) {
    // `buildSection` is truthy for a section holding only an unfilled row, and
    // that is deliberate — but a section that PRINTS nothing must not be
    // appended here as though the model had forgotten it.
    const section = order.includes(key) ? null : buildSection(key, resume);
    if (section && section.groups.some((group) => group.printable)) order.push(key);
  }
  for (const section of resume.extra_sections) {
    if (section.key && !order.includes(section.key)) order.push(section.key);
  }
  return order;
}


export function orderedSectionKeys(resume: ResumeDraft, sectionOrder?: string[]): string[] {
  const modelOrder = resolveSectionOrder(resume);
  if (!sectionOrder || !sectionOrder.length) return modelOrder;
  const valid = new Set<string>([...modelOrder, ...SECTION_KEYS]);
  const order = sectionOrder.filter((key) => valid.has(key));
  return [...order, ...modelOrder.filter((key) => !order.includes(key))];
}








export function resumePlan(
  resume: ResumeDraft,
  sectionOrder?: string[],
  hiddenSections?: string[],
): DocumentPlan {
  const hidden = new Set(hiddenSections ?? []);
  const sections: Section[] = [];
  for (const key of orderedSectionKeys(resume, sectionOrder)) {
    const section = buildSection(key, resume);
    if (section) sections.push({ ...section, hidden: hidden.has(key) });
  }

  const name = displayText(resume.name);
  const contact = contactParts(resume.contact);
  const targetTitle = displayText(resume.target_title);
  const header =
    name || targetTitle || contact.length
      ? {
          name: field(name, ["name"], "Your name"),
          // The headline is its own centred line under the name, in the editor,
          // the PDF and the exported document alike; empty means no line.
          headline: field(targetTitle, ["target_title"], "Headline"),
          contact: field(contact.join(CONTACT_SEPARATOR), ["contact"], "email · phone · city"),
        }
      : null;
  return { header, sections };
}





export function contactParts(contact: unknown): string[] {
  if (contact && typeof contact === "object" && !Array.isArray(contact)) {
    const raw = contact as { email?: unknown; phone?: unknown; location?: unknown; links?: unknown };
    const parts = [displayText(raw.email), displayText(raw.phone), displayText(raw.location)];
    for (const link of Array.isArray(raw.links) ? raw.links : []) {
      const text = displayText(link);
      if (text) parts.push(text);
    }
    return parts.filter(Boolean);
  }
  return (Array.isArray(contact) ? contact : []).map(displayText).filter(Boolean);
}








export function sectionPrints(section: Section): boolean {
  return !section.hidden && section.groups.some((group) => group.printable);
}


export function visibleSections(plan: DocumentPlan): Section[] {
  return plan.sections.filter(sectionPrints);
}


export function printableGroups(section: Section): Group[] {
  return section.groups.filter((group) => group.printable);
}


export function printableBlocks(group: Group): Block[] {
  return group.blocks.filter((block) => block.printable);
}


export function printableItems(
  block: Extract<Block, { kind: "bullets" }>,
): { runs: Run[]; ref: Ref; printable: boolean }[] {
  return block.items.filter((item) => item.printable);
}


export function readRef(resume: ResumeDraft, ref: Ref): unknown {
  return ref.reduce<unknown>(
    (node, key) => (node == null ? undefined : (node as Record<string | number, unknown>)[key]),
    resume,
  );
}








export function writeRef(resume: ResumeDraft, ref: Ref, value: unknown): ResumeDraft {
  if (!ref.length) return resume;
  const [head, ...rest] = ref as [string | number, ...Ref];
  const clone: Record<string | number, unknown> = Array.isArray(resume)
    ? ([...(resume as unknown as unknown[])] as unknown as Record<string | number, unknown>)
    : { ...(resume as unknown as Record<string | number, unknown>) };
  clone[head] = rest.length
    ? writeRef(clone[head] as ResumeDraft, rest, value)
    : value;
  return clone as unknown as ResumeDraft;
}
