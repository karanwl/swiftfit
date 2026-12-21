// What "Copy JD" and "Copy JD + resume" put on the clipboard.
//
// Plain text, because the destination is a textarea, a chat window, or an
// email — never a document. The JD gets a one-line header so a pasted block
// says which job it is, and the two halves are separated by a rule a reader
// can find by eye and a model can find by string.

export interface CopyableJob {
  title?: string;
  company?: string;
  location?: string;
  url?: string;
}

export const JD_RESUME_DIVIDER = "\n\n----------------------------------------\n\n";

export function jobDescriptionText(job: CopyableJob, description: string): string {
  const where = [job.company, job.location].filter(Boolean).join(", ");
  const header = [job.title || "Untitled role", where].filter(Boolean).join(" — ");
  const lines = [header];
  if (job.url) lines.push(job.url);
  return `${lines.join("\n")}\n\n${description.trim()}`.trim();
}

export function jobAndResumeText(job: CopyableJob, description: string, resume: string): string {
  return (
    `JOB DESCRIPTION\n\n${jobDescriptionText(job, description)}` +
    JD_RESUME_DIVIDER +
    `TAILORED RESUME\n\n${resume.trim()}`
  );
}

// A filename for the download the clipboard fallback hands over.
export function copyFileName(job: CopyableJob, what: "jd" | "jd-resume"): string {
  const stem = [job.company, job.title]
    .filter(Boolean)
    .join(" ")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 60);
  return `${stem || "job"}-${what}.txt`;
}
