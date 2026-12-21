import { describe, expect, it } from "vitest";
import { joinScreens } from "../ocr";

// STITCHING SCREENSHOTS OF ONE SCROLLING PAGE. The engine itself is verified
// against real screenshots in a real browser (see `lib/ocr.ts` for the
// measurement); what belongs in a unit test is the seam, because that is
// where a posting gets stated twice or loses a paragraph.

describe("joining what the screenshots said", () => {
  it("drops the slice the second shot repeats", () => {
    const first = "Full job description\nReporting to the Manager of BI\nOwn recurring reporting";
    const second = "Own recurring reporting\nQualifications\n3+ years of analytics";

    expect(joinScreens([first, second]).split("\n")).toEqual([
      "Full job description",
      "Reporting to the Manager of BI",
      "Own recurring reporting",
      "Qualifications",
      "3+ years of analytics",
    ]);
  });

  it("collapses a shot that repeats the whole of the last one", () => {
    // Measured: two pictures of the same screen came out doubled, which is
    // what a person produces by tapping the shutter twice.
    const page = "Full job description\nReporting to the Manager of BI";

    expect(joinScreens([page, page])).toBe(page);
  });

  it("ignores spacing and stray punctuation when matching the seam", () => {
    // The same line read twice is not the same string: OCR moves spaces and
    // invents the odd comma, so an exact compare would find no overlap.
    const first = "Own recurring reporting across the business";
    const second = "Own  recurring reporting across the business,\nQualifications";

    expect(joinScreens([first, second]).split("\n")).toEqual([
      "Own recurring reporting across the business",
      "Qualifications",
    ]);
  });

  it("keeps a heading that recurs later in the posting", () => {
    // Only the LEADING edge of a shot is treated as overlap. A word that
    // shows up again further down is the posting repeating itself, and
    // deleting it would change what the resume is written against.
    const first = "Responsibilities\nBuild dashboards";
    const second = "Build dashboards\nWrite SQL\nResponsibilities";

    expect(joinScreens([first, second]).split("\n")).toEqual([
      "Responsibilities",
      "Build dashboards",
      "Write SQL",
      "Responsibilities",
    ]);
  });

  it("loses nothing when two shots do not overlap at all", () => {
    expect(joinScreens(["Page one", "Page two"]).split("\n")).toEqual(["Page one", "Page two"]);
  });

  it("survives a blank read", () => {
    expect(joinScreens([])).toBe("");
    expect(joinScreens(["", "  \n \n"])).toBe("");
    expect(joinScreens(["", "Qualifications"])).toBe("Qualifications");
  });
});
