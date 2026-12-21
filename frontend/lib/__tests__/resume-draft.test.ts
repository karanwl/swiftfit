import { describe, expect, it } from "vitest";
import {
  addCustomSection,
  addEntry,
  emptyResume,
  extraSectionKey,
  missingSectionKeys,
  type ResumeDraft,
} from "@/lib/resume-draft";
import { resumePlan, sectionPrints } from "@/lib/resume-plan";

function draft(): ResumeDraft {
  return {
    ...emptyResume(),
    name: "Dana Reyes",
    experience: [
      { title: "Analyst", company: "Acme", location: "", dates: "2022–", subtitle: "", bullets: [] },
    ],
  };
}

describe("adding to the document", () => {
  it("adds a role at the top, where a newer job belongs", () => {
    const next = addEntry(draft(), "experience");
    expect(next.experience).toHaveLength(2);
    expect(next.experience[0]!.title).toBe("");
    expect(next.experience[1]!.title).toBe("Analyst");
  });

  it("adds education and certifications at the end, where an older one belongs", () => {
    expect(addEntry(draft(), "education").education).toHaveLength(1);
    expect(addEntry(draft(), "certifications").certifications).toEqual([""]);
  });

  it("creates the projects section the first time a project is added", () => {
    const next = addEntry(draft(), "projects");
    expect(next.additional_sections[0]!.heading).toBe("Projects");
    expect(next.additional_sections[0]!.items).toHaveLength(1);
  });

  it("shows a blank row on the surface and keeps it out of the document", () => {
    // The whole reason a blank row is a real row: "+ role" has to appear to do
    // something, and the PDF must not gain a heading over empty space.
    const next = addEntry({ ...emptyResume(), name: "Dana" }, "experience");
    const plan = resumePlan(next, ["experience"], []);
    const section = plan.sections.find((item) => item.key === "experience");
    expect(section).toBeDefined();
    expect(sectionPrints(section!)).toBe(false);
  });

  it("does not touch a resume for a section it does not know", () => {
    const before = draft();
    expect(addEntry(before, "nonsense")).toBe(before);
  });
});

describe("adding a custom section", () => {
  it("arrives named, with one row, so the heading is visible immediately", () => {
    const { resume, key } = addCustomSection(draft(), "Publications");
    expect(key).toBe("extra:publications");
    expect(resume.extra_sections[0]!.title).toBe("Publications");
    expect(resume.extra_sections[0]!.items).toHaveLength(1);
    expect(resumePlan(resume, [key], []).sections.some((s) => s.key === key)).toBe(true);
  });

  it("does not let a second section of the same name become the first", () => {
    // The backend recomputes the key from the title, so two "Awards" sections
    // would collide there and the second would silently overwrite the first.
    const one = addCustomSection(draft(), "Awards");
    const two = addCustomSection(one.resume, "Awards");
    expect(two.key).not.toBe(one.key);
    expect(two.resume.extra_sections.map((section) => section.key)).toEqual([
      "extra:awards", "extra:awards-2",
    ]);
  });

  it("slugifies the way the backend does", () => {
    expect(extraSectionKey("Selected Publications & Talks")).toBe("extra:selected-publications-talks");
    expect(extraSectionKey("!!!")).toBe("extra:section");
  });
});

describe("which sections are missing", () => {
  it("names the ones with nothing in them", () => {
    expect(missingSectionKeys(draft())).toEqual([
      "summary", "skills", "projects", "education", "certifications",
    ]);
  });

  it("stops naming one once it has content", () => {
    const filled = { ...draft(), summary: "Ships things." };
    expect(missingSectionKeys(filled)).not.toContain("summary");
  });

  it("treats a projects section with no items as missing", () => {
    // `buildSection` skips it, so offering it as present would offer a section
    // the reader cannot see.
    const empty = { ...draft(), additional_sections: [{ heading: "Projects", items: [] }] };
    expect(missingSectionKeys(empty)).toContain("projects");
  });
});
