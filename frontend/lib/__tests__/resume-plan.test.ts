import { describe, expect, it } from "vitest";
import fixtures from "@/lib/__fixtures__/document-plan.json";
import type { ResumeDraft } from "@/lib/resume-draft";
import {
  displayText, joinParts, readRef, resumePlan, richRuns, writeRef,
  type DocumentPlan,
} from "@/lib/resume-plan";














interface Fixture {
  name: string;
  why: string;
  normalized: ResumeDraft;
  section_order: string[] | null;
  hidden_sections: string[] | null;
  plan: DocumentPlan;
}

const CASES = fixtures as unknown as Fixture[];

describe("the editor's plan matches the one the PDF is built from", () => {
  for (const fixture of CASES) {
    it(fixture.name, () => {
      const plan = resumePlan(
        fixture.normalized,
        fixture.section_order ?? undefined,
        fixture.hidden_sections ?? undefined,
      );
      expect(plan, fixture.why).toEqual(fixture.plan);
    });
  }

  it("covers more than the happy path", () => {
    // A guard on the guard: someone regenerating the fixtures down to one tidy
    // resume would leave this suite green and meaningless.
    expect(CASES.length).toBeGreaterThanOrEqual(4);
    expect(CASES.some((c) => (c.hidden_sections ?? []).length)).toBe(true);
  });
});

describe("tailored header", () => {
  it("sets the headline on its own line, apart from the contact details", () => {
    const resume = CASES[0]!.normalized;
    const plan = resumePlan({ ...resume, target_title: "Senior Data Engineer | Python · Spark" });
    expect(plan.header?.headline.text).toBe("Senior Data Engineer | Python · Spark");
    expect(plan.header?.contact.text).not.toContain("Senior Data Engineer");
    const noContact = resumePlan({ ...resume, target_title: "Senior Data Engineer", contact: { email: "", phone: "", location: "", links: [] } });
    expect(noContact.header?.headline.text).toBe("Senior Data Engineer");
    expect(noContact.header?.contact.text).toBe("");
    expect(resumePlan({ ...resume, target_title: "" }).header?.headline.text).toBe("");
  });
});

describe("inline text", () => {
  it("turns **spans** into bold runs instead of printing asterisks", () => {
    expect(richRuns("Cut latency by **60%** overall")).toEqual([
      { text: "Cut latency by ", bold: false },
      { text: "60%", bold: true },
      { text: " overall", bold: false },
    ]);
  });

  it("keeps the spaces around a bold run", () => {
    const joined = richRuns("a **b** c").map((run) => run.text).join("");
    expect(joined).toBe("a b c");
  });

  it("drops an unpaired marker rather than showing it", () => {
    expect(richRuns("half **open").map((r) => r.text).join("")).toBe("half open");
  });

  it("folds dashes the way the PDF does", () => {
    expect(displayText("supply chain — logistics")).toBe("supply chain - logistics");
    expect(displayText("2022 – 2024")).toBe("2022 - 2024");
  });

  it("drops the separator when a field is empty", () => {
    const f = (text: string) => ({ text, ref: null, placeholder: "" });
    expect(joinParts([f("Analyst"), f("")])).toBe("Analyst");
    expect(joinParts([f(""), f("Harborline")])).toBe("Harborline");
    expect(joinParts([f("Analyst"), f("Harborline")])).toBe("Analyst - Harborline");
  });
});

describe("refs", () => {
  const draft = CASES[0]!.normalized;

  it("reads the value a block points at", () => {
    expect(readRef(draft, ["experience", 0, "title"])).toBe("Senior Data Analyst");
  });

  it("writes without mutating the draft", () => {
    const next = writeRef(draft, ["experience", 0, "title"], "Staff Analyst");
    expect(readRef(next, ["experience", 0, "title"])).toBe("Staff Analyst");
    expect(readRef(draft, ["experience", 0, "title"])).toBe("Senior Data Analyst");
  });

  it("shares every branch it did not touch", () => {
    // React re-renders on identity. A deep clone per keystroke would remount
    // every editable span in the document and take the caret with it.
    const next = writeRef(draft, ["experience", 0, "title"], "Staff Analyst");
    expect(next.education).toBe(draft.education);
    expect(next.experience).not.toBe(draft.experience);
  });

  it("round-trips every editable ref in the plan", () => {
    const plan = resumePlan(draft);
    const refs: (string | number)[][] = [];
    for (const section of plan.sections) {
      if (section.title_ref) refs.push(section.title_ref);
      for (const group of section.groups) {
        for (const block of group.blocks) {
          if (block.kind === "para") refs.push(block.ref);
          if (block.kind === "skill") refs.push(block.label.ref!, block.items.ref!);
          if (block.kind === "entry") refs.push(...block.parts.map((p) => p.ref!), block.right.ref!);
          if (block.kind === "subtitle") refs.push(...block.parts.map((p) => p.ref!));
          if (block.kind === "bullets") refs.push(...block.items.map((i) => i.ref));
        }
      }
    }
    expect(refs.length).toBeGreaterThan(10);
    for (const ref of refs) {
      // Every ref must land on something real. A ref off the end of an array
      // is how an edit silently writes to a field nothing renders.
      expect(readRef(draft, ref), `${ref.join(".")} points at nothing`).toBeDefined();
    }
  });
});
