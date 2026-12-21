import { describe, expect, it } from "vitest";
import { JD_RESUME_DIVIDER, copyFileName, jobAndResumeText, jobDescriptionText } from "../copy-text";

const job = { title: "Data Analyst", company: "Northwind", location: "Toronto, ON", url: "https://x.test/j/1" };

describe("copy text", () => {
  it("heads the description with the job, where it is, and its link", () => {
    expect(jobDescriptionText(job, "  Build dashboards.\n")).toBe(
      "Data Analyst — Northwind, Toronto, ON\nhttps://x.test/j/1\n\nBuild dashboards.",
    );
  });

  it("survives a job with nothing but a description", () => {
    expect(jobDescriptionText({}, "Do the work")).toBe("Untitled role\n\nDo the work");
  });

  it("joins the description and the resume under labelled headings and a rule", () => {
    const text = jobAndResumeText(job, "Build dashboards.", "SAM RIVERA\n\nSUMMARY\n");
    expect(text.startsWith("JOB DESCRIPTION\n\nData Analyst — Northwind")).toBe(true);
    expect(text).toContain(JD_RESUME_DIVIDER + "TAILORED RESUME\n\nSAM RIVERA");
    expect(text.endsWith("SUMMARY")).toBe(true);
  });

  it("names the fallback download after the job", () => {
    expect(copyFileName(job, "jd")).toBe("northwind-data-analyst-jd.txt");
    expect(copyFileName({ title: "C++ / Go (Sr.)" }, "jd-resume")).toBe("c-go-sr-jd-resume.txt");
    expect(copyFileName({}, "jd")).toBe("job-jd.txt");
  });
});
