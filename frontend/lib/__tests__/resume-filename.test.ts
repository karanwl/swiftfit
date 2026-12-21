import { describe, expect, it } from "vitest";

import { resumeFileName, shortCompany } from "@/lib/resume-filename";

// THE SAME CASES THE BACKEND PINS, in tests/test_download_filenames.py. The
// rule is implemented twice because `link.download` overrides the server
// header and two download paths never see one; these keep the two in step.
describe("the company stays recognisable", () => {
  it.each([
    ["Sam Rivera", "CMiC", "Resume_Sam_CMiC.pdf"],
    ["Ben Aturu", "EllisDon", "Resume_Ben_EllisDon.pdf"],
    ["Margaret Chen", "Metro Supply Chain", "Resume_Margaret_MetroSupplyChain.pdf"],
    ["Sam Rivera", "Computer Methods International Corp", "Resume_Sam_CMI.pdf"],
    ["Rosa Delgado", "Scarborough Health Network", "Resume_Rosa_SHN.pdf"],
    ["Nikhil Sharma", "Restaurant Brands International", "Resume_Nikhil_RBI.pdf"],
    ["Ada Byron", "Float Financial Inc.", "Resume_Ada_FloatFinancial.pdf"],
    ["Ada Byron", "Jobber Ltd", "Resume_Ada_Jobber.pdf"],
    ["Jose Alvarez", "Nestle S.A.", "Resume_Jose_Nestle.pdf"],
    ["Priya Raman", "Bank of Montreal", "Resume_Priya_BankofMontreal.pdf"],
  ])("%s at %s", (name, company, expected) => {
    expect(resumeFileName(name, company, "pdf")).toBe(expected);
  });
});

describe("a missing part is left out rather than faked", () => {
  it.each([
    ["Chloe Bennett", "", "Resume_Chloe.pdf"],
    ["", "Jobber", "Resume_Jobber.pdf"],
    ["", "", "Resume.pdf"],
    ["   ", "   ", "Resume.pdf"],
  ])("%s / %s", (name, company, expected) => {
    expect(resumeFileName(name, company, "pdf")).toBe(expected);
  });

  it("never emits a double underscore when the company is all noise", () => {
    for (const noise of ["A", "&", "Inc.", "Ltd", "of the"]) {
      expect(resumeFileName("Sam Rivera", noise, "pdf")).not.toContain("__");
    }
  });
});

it("folds accents rather than dropping the letters", () => {
  expect(resumeFileName("José Álvarez", "Peñoles", "pdf")).toBe("Resume_Jose_Penoles.pdf");
});

it("does not cut a name in half at an apostrophe", () => {
  // Splitting on it would offer "O" as this person's first name.
  expect(resumeFileName("Siobhan O'Brien", "", "pdf")).toBe("Resume_Siobhan.pdf");
  expect(resumeFileName("O'Brien", "", "pdf")).toBe("Resume_OBrien.pdf");
  expect(resumeFileName("Renée D’Angelo", "", "pdf")).toBe("Resume_Renee.pdf");
});

it("normalises the extension", () => {
  expect(resumeFileName("Sam Rivera", "CMiC", "docx")).toBe("Resume_Sam_CMiC.docx");
  expect(resumeFileName("Sam Rivera", "CMiC", "")).toBe("Resume_Sam_CMiC.pdf");
  expect(resumeFileName("Sam Rivera", "CMiC", ".PDF")).toBe("Resume_Sam_CMiC.pdf");
});

it("keeps a two-letter acronym but prefers the word over a one-letter one", () => {
  expect(shortCompany("Scarborough Health Network Regional Authority")).toBe("SHNRA");
  expect(shortCompany("Telecommunications")).toBe("Telecommunications");
});

describe("the role part", () => {
  it("is appended as the server sent it", () => {
    expect(resumeFileName("Ada Lovelace", "Acme Inc.", "pdf", "DataAnalyst_v2")).toBe(
      "Resume_Ada_Acme_DataAnalyst_v2.pdf",
    );
  });

  it("is optional, so a base resume keeps its old name", () => {
    expect(resumeFileName("Ada Lovelace", "", "pdf")).toBe("Resume_Ada.pdf");
    expect(resumeFileName("Ada Lovelace", "Acme", "docx", "")).toBe("Resume_Ada_Acme.docx");
  });

  it("cannot put anything unsafe into a filename", () => {
    expect(resumeFileName("Ada", "Acme", "pdf", 'X"/../evil')).toBe("Resume_Ada_Acme_Xevil.pdf");
  });
});
