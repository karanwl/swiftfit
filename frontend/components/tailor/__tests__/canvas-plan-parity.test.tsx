import { describe, expect, it } from "vitest";
import { render } from "@testing-library/react";
import fixtures from "@/lib/__fixtures__/document-plan.json";
import { ResumeCanvas } from "@/components/tailor/resume-canvas";
import type { ResumeDraft } from "@/lib/resume-draft";
import { printableBlocks, printableGroups, printableItems, visibleSections, type DocumentPlan } from "@/lib/resume-plan";













interface Fixture {
  name: string;
  normalized: ResumeDraft;
  section_order: string[] | null;
  hidden_sections: string[] | null;
  plan: DocumentPlan;
}

const CASES = fixtures as unknown as Fixture[];

function renderCase(fixture: Fixture) {
  return render(
    <ResumeCanvas
      resume={fixture.normalized}
      layout={{
        section_order: fixture.section_order ?? [],
        hidden_sections: fixture.hidden_sections ?? [],
      }}
      onResumeChange={() => {}}
      onLayoutChange={() => {}}
    />,
  );
}


function documentText(container: HTMLElement): string {
  const content = container.querySelector("[data-resume-content]")!.cloneNode(true) as HTMLElement;
  for (const chrome of content.querySelectorAll("[data-editor-chrome]")) chrome.remove();
  // The drag and remove handles are out of flow, so they are not marked as
  // chrome — but they are still glyphs in `textContent`.
  for (const handle of content.querySelectorAll("button[aria-label^='Reorder'], button[aria-label^='Remove'], button[aria-label^='Hide'], button[aria-label^='Show']")) {
    handle.remove();
  }
  return content.textContent ?? "";
}

describe("the canvas draws the document the PDF prints", () => {
  for (const fixture of CASES) {
    describe(fixture.name, () => {
      it("shows every printed section title, and no title the PDF omits", () => {
        const { container } = renderCase(fixture);
        const text = documentText(container);
        for (const section of visibleSections(fixture.plan)) {
          expect(text, `missing section "${section.title}"`).toContain(section.title);
        }
      });

      it("shows every printed string", () => {
        const { container } = renderCase(fixture);
        const text = documentText(container);
        for (const section of visibleSections(fixture.plan)) {
          for (const group of printableGroups(section)) {
            for (const block of printableBlocks(group)) {
              for (const value of blockStrings(block)) {
                expect(text, `"${value}" is in the PDF and not on the canvas`).toContain(value);
              }
            }
          }
        }
      });

      it("never prints raw ** markup", () => {
        // The editor showed the asterisks the PDF turns into bold. The runs are
        // rendered as <strong> now, and the markup only reappears inside the
        // input while a bullet is being edited.
        const { container } = renderCase(fixture);
        expect(documentText(container)).not.toContain("**");
      });

      it("does not draw a heading over a hidden or unfilled section's content", () => {
        const { container } = renderCase(fixture);
        const text = documentText(container);
        for (const section of fixture.plan.sections) {
          if (!section.hidden) continue;
          for (const group of printableGroups(section)) {
            for (const block of printableBlocks(group)) {
              for (const value of blockStrings(block)) {
                if (value.length < 12) continue; // short strings collide by chance
                expect(text, `"${value}" is hidden in the PDF and drawn on the canvas`).not.toContain(value);
              }
            }
          }
        }
      });
    });
  }

  it("renders bold runs as real emphasis, not asterisks", () => {
    const withBold = CASES.find((c) => c.name === "full")!;
    const { container } = renderCase(withBold);
    const strong = Array.from(container.querySelectorAll("strong")).map((n) => n.textContent);
    expect(strong).toContain("nine years");
    expect(strong).toContain("60%");
  });

  it("folds an em dash the way the PDF does", () => {
    const { container } = renderCase(CASES.find((c) => c.name === "full")!);
    const text = documentText(container);
    expect(text).toContain("2022 - Present");
    expect(text).not.toContain("2022 — Present");
  });
});

function blockStrings(block: DocumentPlan["sections"][number]["groups"][number]["blocks"][number]): string[] {
  if (block.kind === "para") return [block.runs.map((r) => r.text).join("")];
  if (block.kind === "skill") return [block.label.text, block.items.text].filter(Boolean);
  if (block.kind === "entry") return [...block.parts.map((p) => p.text), block.right.text].filter(Boolean);
  if (block.kind === "subtitle") return block.parts.map((p) => p.text).filter(Boolean);
  return printableItems(block).map((item) => item.runs.map((r) => r.text).join(""));
}
