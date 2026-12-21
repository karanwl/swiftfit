import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MAX_UPLOAD_BYTES, ResumeIntake } from "@/components/ui/resume-intake";

// Vercel caps a function's request body at 4.5 MB, and every upload goes
// through the /api proxy function. A file past MAX_UPLOAD_BYTES must be
// refused in the browser with a sentence, never sent to meet Vercel's 413.

function fileOf(size: number, name = "resume.pdf"): File {
  const file = new File(["x"], name, { type: "application/pdf" });
  Object.defineProperty(file, "size", { value: size });
  return file;
}

function pick(container: HTMLElement, file: File) {
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [file] } });
}

describe("ResumeIntake upload size", () => {
  it("refuses a file over the host's limit without sending it", () => {
    const onSubmit = vi.fn();
    const { container } = render(<ResumeIntake onSubmit={onSubmit} pending={false} />);
    pick(container, fileOf(MAX_UPLOAD_BYTES + 1, "huge.pdf"));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText(/huge\.pdf is 4\.0 MB; the limit is 4 MB/)).toBeTruthy();
  });

  it("sends a normal resume", () => {
    const onSubmit = vi.fn();
    const { container } = render(<ResumeIntake onSubmit={onSubmit} pending={false} />);
    const file = fileOf(200 * 1024);
    pick(container, file);
    expect(onSubmit).toHaveBeenCalledWith(file);
  });

  it("stays under Vercel's 4.5 MB function body limit, with room for multipart framing", () => {
    expect(MAX_UPLOAD_BYTES).toBeLessThanOrEqual(4.5 * 1024 * 1024 - 64 * 1024);
  });
});
