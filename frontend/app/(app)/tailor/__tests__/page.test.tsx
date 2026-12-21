import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import TailorPage from "../page";
import { ApiError } from "@/lib/api";

vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children: React.ReactNode }) => (
    <a href={href}>{children}</a>
  ),
}));

const searchParams = vi.hoisted(() => ({ value: new URLSearchParams() }));
const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  useSearchParams: () => searchParams.value,
  useRouter: () => ({ push, replace: vi.fn(), prefetch: vi.fn() }),
}));

const api = vi.hoisted(() => vi.fn());
// Takes the path: several tests answer differently for the PDF and the
// plain-text render, which are both fetched through it.
const apiBlob = vi.hoisted(() =>
  vi.fn((_path: string) => Promise.resolve(new Blob(["%PDF-1.4"]))),
);
// `ApiError` IS PART OF THE MOCK. The page asks a failed request which status
// it carried, with `instanceof` — the house pattern — so a mock that omits the
// class does not make the page simpler to test, it makes it throw on render.
vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, api, apiBlob };
});

// The last step of every download. Mocked so the tests can read the bytes and
// the filename that reach the disk — and because jsdom has no
// `URL.createObjectURL` for the real one to call.
const downloadBlob = vi.hoisted(() => vi.fn());
vi.mock("@/lib/download", () => ({ downloadBlob }));

function tailoringRun(overrides: Record<string, unknown> = {}) {
  return {
    id: "r1",
    kind: "tailoring",
    status: "completed",
    company: "Northwind",
    role_title: "Senior Data Analyst",
    created_at: "2026-08-04T12:00:00+00:00",
    ...overrides,
  };
}



function serve(runs: Array<Record<string, unknown>>, details: Record<string, unknown> = {}) {
  api.mockImplementation((path: string) => {
    if (path === "/api/agent/runs?kind=tailoring") return Promise.resolve({ runs });
    const id = path.match(/runs\/([^/]+)\/status/)?.[1] ?? "";
    return Promise.resolve(details[id] ?? runs.find((run) => run.id === id) ?? {});
  });
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TailorPage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.mockReset();
  apiBlob.mockClear();
  downloadBlob.mockClear();
  push.mockClear();
  searchParams.value = new URLSearchParams();
});

describe("Tailor page", () => {
  it("recognises a tailoring run from its kind", async () => {
    serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "\\documentclass{article}" } } });
    show();

    expect(await screen.findByText(/tailored before the editor existed/)).toBeInTheDocument();
    expect(screen.queryByText(/No tailored resume yet/)).toBeNull();
  });

  it("opens the run the link asked for, not the most recent one", async () => {
    searchParams.value = new URLSearchParams("run=r2");
    serve(
      [tailoringRun({ id: "r1" }), tailoringRun({ id: "r2", role_title: "Analytics Lead" })],
      {
        // Discriminated by the run's own fields rather than by LaTeX in a
        // textarea, since there is no longer a textarea to read.
        r1: { ...tailoringRun({ id: "r1" }), result: { latex: "FIRST", resume: resumeNamed("First Person") } },
        r2: { ...tailoringRun({ id: "r2" }), result: { latex: "SECOND", resume: resumeNamed("Second Person") } },
      },
    );
    show();

    // The name is the visible text on the document; its aria-label is the
    // generic field name, so this reads the value rather than the label.
    expect(await screen.findByText("Second Person")).toBeInTheDocument();
    expect(screen.queryByText("First Person")).toBeNull();
  });

  it("opens a linked run the recent-runs list does not reach", async () => {
    // `/api/agent/runs` returns the thirty most recent. Resolving a linked run
    // by searching that page meant the thirty-first tailored resume onwards
    // opened as whatever ran last — a different job, under a heading the
    // reader had asked for by id. The id alone is enough to load the run.
    searchParams.value = new URLSearchParams("run=older");
    serve([tailoringRun({ id: "r1" })], {
      r1: { ...tailoringRun({ id: "r1" }), result: { latex: "RECENT", resume: resumeNamed("Recent Run") } },
      older: {
        ...tailoringRun({ id: "older" }),
        result: { latex: "OLDER", resume: resumeNamed("Older Run") },
      },
    });
    show();

    expect(await screen.findByText("Older Run")).toBeInTheDocument();
    expect(screen.queryByText("Recent Run")).toBeNull();
  });

  it("says so rather than silently showing a different resume", async () => {
    // The one case a link cannot be honoured: the run is gone, or was never
    // this user's. There is no resume to show, and showing another job's is
    // the failure this notice exists to prevent.
    searchParams.value = new URLSearchParams("run=gone");
    api.mockImplementation((path: string) => {
      if (path === "/api/agent/runs?kind=tailoring") {
        return Promise.resolve({ runs: [tailoringRun()] });
      }
      if (path.includes("/runs/gone/")) {
        return Promise.reject(new ApiError("Run not found", 404, {}));
      }
      return Promise.resolve({ ...tailoringRun(), result: { latex: "ONLY", resume } });
    });
    show();

    expect(await screen.findByText(/no longer available/)).toBeInTheDocument();
    expect(screen.queryByText("Sam Rivera")).toBeNull();
  });

  it("retires a picked run when the link moves to another one", async () => {
    // Changing the query string does not remount this page, so a run picked
    // here used to outlive the URL it was picked under: follow a fresh
    // /tailor?run=<other> link afterwards and the picked run kept winning.
    serve(
      [tailoringRun({ id: "r1" }), tailoringRun({ id: "r2", role_title: "Analytics Lead" })],
      {
        r1: { ...tailoringRun({ id: "r1" }), result: { latex: "FIRST", resume: resumeNamed("First Person") } },
        r2: { ...tailoringRun({ id: "r2" }), result: { latex: "SECOND", resume: resumeNamed("Second Person") } },
      },
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    // A FRESH ELEMENT EACH TIME. React bails out of a re-render handed the
    // referentially identical element, so reusing one would test nothing.
    const tree = () => (
      <QueryClientProvider client={client}>
        <TailorPage />
      </QueryClientProvider>
    );
    const view = render(tree());

    fireEvent.change(await screen.findByLabelText("Tailoring run"), { target: { value: "r2" } });
    expect(await screen.findByText("Second Person")).toBeInTheDocument();

    // The same mounted page, a different query string — which is what a
    // client-side link from Applications does.
    searchParams.value = new URLSearchParams("run=r1");
    view.rerender(tree());

    expect(await screen.findByText("First Person")).toBeInTheDocument();
    expect(screen.queryByText("Second Person")).toBeNull();
  });

  it("ignores runs that are not tailoring runs", async () => {
    // The list is every run the user has — job searches and JD refetches
    // included. Only tailoring runs produce a resume.
    serve([
      { id: "s1", kind: "job_search", status: "completed", company: "Job search" },
      { id: "f1", kind: "jd_refetch", status: "completed" },
    ]);
    show();

    expect(await screen.findByText("No tailored resume yet")).toBeInTheDocument();
  });

  it("explains an in-flight run instead of showing an empty editor", async () => {
    serve([tailoringRun({ status: "running" })], { r1: { ...tailoringRun({ status: "running" }) } });
    show();

    expect(await screen.findByText(/still being written/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Resume LaTeX source")).not.toBeInTheDocument();
  });

  it("surfaces why a failed run has no resume", async () => {
    serve([tailoringRun({ status: "failed", error: "Provider rejected the request." })], {
      r1: { ...tailoringRun({ status: "failed", error: "Provider rejected the request." }) },
    });
    show();

    expect(await screen.findByText("Provider rejected the request.")).toBeInTheDocument();
  });

  it("does not label a finished run with a status that is not its own", async () => {
    // The pipeline writes "completed"; this page checked for "succeeded",
    // so every finished run was labelled as though something were still off.
    serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x" } } });
    show();

    const option = await screen.findByRole("option");
    expect(option.textContent).toContain("Senior Data Analyst · Northwind");
    expect(option.textContent).not.toContain("completed");
  });

  function resumeNamed(name: string) {
    return { ...resume, name };
  }

  const resume = {
    name: "Sam Rivera",
    contact: ["sam@example.com"],
    summary: "Ships things.",
    skills_section_title: "Technical Skills",
    skills: [],
    experience: [],
    education: [],
    certifications: [],
    additional_sections: [],
    extra_sections: [],
  };

  it("defaults to the document editor when the run has a structured resume", async () => {
    // The document surface is the ONLY structured editor now: the resume is a
    // page you click into, rather than a form beside a PDF you cannot touch.
    serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
    show();

    // `findBy`, not `getBy`: the page seeds its draft from the run result in an
    // effect, so the static shell paints before the resume does.
    expect(
      await screen.findByRole("button", { name: /Professional Summary, click to edit/ }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Drag a handle to reorder/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Resume LaTeX source")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Builder" })).toBeNull();
  });

  it("reports the run's measured page verdict instead of an estimate", async () => {
    // The server measures the rendered page tree now. The legacy estimate
    // fields are still on the wire beside them, and the caption has to report
    // the measurement rather than the estimate it happens to sit next to.
    serve([tailoringRun()], {
      r1: {
        ...tailoringRun(),
        result: {
          latex: "x",
          resume,
          measured_page_count: 1,
          last_page_fill_ratio: 0.96,
          density_satisfied: true,
          within_bounds: true,
          measurement_supported: true,
          page_budget: 1,
          over_budget: false,
          under_filled: false,
          estimated_pages: 0.91,
          estimated_page_count: 1,
        },
      },
    });
    show();

    expect(
      await screen.findByRole("button", { name: /Professional Summary, click to edit/ }),
    ).toBeInTheDocument();
    expect(await screen.findByText("96% of the last page")).toBeInTheDocument();
    expect(screen.getByText(/Measured from the rendered PDF/)).toBeInTheDocument();
    expect(screen.queryByText(/Estimated\. Compile/)).toBeNull();
  });

  describe("the run's own warnings", () => {
    // A run that missed the density floor still ships, and it used to arrive
    // looking exactly like one that cleared it: the diagnosis was in the
    // result and no surface read it. These pin that the reader is told, and
    // that a run predating the field is not.
    const warning =
      "The final page is only 41% full (needs 70%). Add a recent role or shorten the summary.";

    it("shows a shortfall the page gate reported on the finished document", async () => {
      serve([tailoringRun()], {
        r1: {
          ...tailoringRun(),
          result: {
            latex: "x",
            resume,
            measured_page_count: 1,
            last_page_fill_ratio: 0.41,
            density_satisfied: false,
            warnings: [warning],
          },
        },
      });
      show();

      await screen.findByRole("button", { name: /Professional Summary, click to edit/ });
      const banner = await screen.findByText(warning);
      // The warning tone, not the neutral slip: this is a defect report and has
      // to read as one from across the room.
      expect(banner.className).toContain("text-flag");
    });

    it("shows every warning, not just the first", async () => {
      const second = "The third page breaks a section across the fold.";
      serve([tailoringRun()], {
        r1: {
          ...tailoringRun(),
          result: { latex: "x", resume, warnings: [warning, second] },
        },
      });
      show();

      expect(await screen.findByText(warning)).toBeInTheDocument();
      expect(await screen.findByText(second)).toBeInTheDocument();
      expect(document.querySelectorAll("[class*='bg-flag-soft']")).toHaveLength(2);
    });

    it("renders no banner at all for a run that predates the field", async () => {
      // Legacy runs carry no `warnings` key, and a passing page carries an
      // empty list. Neither may paint an empty banner or throw.
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();

      await screen.findByRole("button", { name: /Professional Summary, click to edit/ });
      expect(document.querySelectorAll("[class*='bg-flag-soft']")).toHaveLength(0);
    });
  });

  it("does not show the coverage report panel beside the finished resume", async () => {
    serve([tailoringRun()], { r1: { ...tailoringRun(), result: {
      latex: "x", resume,
      coverage_report: {
        note: "Advisory: verify against the source.",
        requirements: [{ term: "Node.js", required: true, source_support: "direct", page_status: "not_visible" }],
        warnings: [{ kind: "thin_role", entry: "Engineer", message: "Review this role." }],
      },
    } } });
    show();
    await screen.findByRole("button", { name: /Professional Summary, click to edit/ });
    expect(screen.queryByText("Review job requirements and resume cautions")).not.toBeInTheDocument();
    expect(screen.queryByText(/Review this role/)).not.toBeInTheDocument();
  });

  it("saves a field edit through the resume endpoint, translating projects on the way out", async () => {
    serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
    show();

    fireEvent.click(await screen.findByRole("button", { name: /Professional Summary, click to edit/ }));
    const summary = screen.getByLabelText("Professional Summary");
    fireEvent.change(summary, { target: { value: "Ships bigger things." } });
    fireEvent.keyDown(summary, { key: "Enter", metaKey: true });

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/agent/runs/r1/resume",
        expect.objectContaining({
          method: "POST",
          body: { resume: expect.objectContaining({ summary: "Ships bigger things." }) },
        }),
      ),
    );
  });

  it("explains a LaTeX-locked resume instead of offering an editor", async () => {
    serve([tailoringRun()], {
      r1: { ...tailoringRun(), result: { latex: "x", resume, manual_latex_saved: true } },
    });
    show();

    expect(await screen.findByText(/hand-edited in LaTeX/)).toBeInTheDocument();
    expect(screen.getByText(/tailor again to start a fresh, editable resume/)).toBeInTheDocument();
    // No structured editor is offered for it, and no dead tab either.
    expect(screen.queryByText(/Drag the handle beside a section/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Advanced: LaTeX" })).toBeNull();
  });

  it("applies a layout change through the layout endpoint", async () => {
    serve([tailoringRun()], {
      r1: {
        ...tailoringRun(),
        result: {
          latex: "x",
          resume,
          layout: {
            section_order: ["summary"],
            hidden_sections: [],
            margin_vertical_in: 0.55,
            margin_horizontal_in: 0.55,
            font_size_pt: 10,
            line_spacing: 1,
          },
        },
      },
    });
    show();

    // Layout is applied the same way: change it, and it takes effect. The
    // margin control is a number input on the document, not a form to submit.
    const marginField = await screen.findByLabelText(/Top\/bottom margin/i);
    fireEvent.change(marginField, { target: { value: "0.8" } });

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        "/api/agent/runs/r1/layout",
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });

  it("sends only the number the reader moved, never the whole panel", async () => {
    /* The page used to post all four metrics on every layout save, and the
       server read each of them as a deliberate choice — so a reorder froze the
       page against future re-fits, and a resume kept rendering at a layout
       chosen for a shorter draft. Only pins go back now. */
    serve([tailoringRun()], {
      r1: {
        ...tailoringRun(),
        result: {
          latex: "x",
          resume,
          layout: {
            section_order: ["summary"],
            hidden_sections: [],
            // The RESOLVED layout: a margin the fitter tightened for this
            // document, not a number anyone typed.
            margin_vertical_in: 0.43,
            margin_horizontal_in: 0.43,
            font_size_pt: 10,
            line_spacing: 1,
            pins: {},
            fitted: { margin_vertical_in: 0.43, margin_horizontal_in: 0.43, font_size_pt: 10, line_spacing: 1 },
          },
        },
      },
    });
    show();

    fireEvent.change(await screen.findByLabelText(/Text size/i), { target: { value: "11" } });

    await waitFor(() => {
      const post = api.mock.calls.find(
        (call) => String(call[0]).endsWith("/layout") && call[1]?.method === "POST",
      );
      expect(post?.[1]?.body).toEqual({
        section_order: ["summary"],
        hidden_sections: [],
        font_size_pt: 11,
      });
    });
  });

  it("does not save a document it has only just loaded", async () => {
    serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
    show();

    await screen.findByRole("button", { name: /Professional Summary, click to edit/ });
    await new Promise((resolve) => setTimeout(resolve, 1200));

    const saves = api.mock.calls.filter((call) => String(call[0]).endsWith("/resume"));
    expect(saves).toHaveLength(0);
  });

  describe("which renderer draws the PDF", () => {
    it("asks the server for an ordinary resume", async () => {
      // The server draws the same document plan the LaTeX comes from.
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();

      await waitFor(() =>
        expect(apiBlob).toHaveBeenCalledWith("/api/agent/runs/r1/resume.pdf"),
      );
    });

  });


  describe("taking the resume off the page", () => {
    // Most applications end in a TEXTAREA, not an upload. The page only ever
    // answered the upload, and the workaround — drag-selecting the PDF — picks
    // up page furniture, drops the bullet marks, and on some viewers scrambles
    // the header line.

    function clipboardWrites(): string[] {
      const written: string[] = [];
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: async (text: string) => { written.push(text); } },
      });
      return written;
    }

    function noClipboard() {
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    }

    it("copies the tailored resume as text the server rendered", async () => {
      const written = clipboardWrites();
      apiBlob.mockImplementation((path: string) =>
        Promise.resolve(new Blob([path.endsWith("resume.txt") ? "SAM RIVERA\n\nSUMMARY" : "%PDF-1.4"])),
      );
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Copy text" }));

      await waitFor(() => expect(written).toEqual(["SAM RIVERA\n\nSUMMARY"]));
      // FROM THE SERVER, which flattens the same document plan the PDF is set
      // from. Building it here would be a fourth renderer with its own opinion
      // about the document.
      expect(apiBlob).toHaveBeenCalledWith("/api/agent/runs/r1/resume.txt");
    });

    function serveWithJob(details: Record<string, unknown>) {
      api.mockImplementation((path: string) => {
        if (path === "/api/agent/runs?kind=tailoring") return Promise.resolve({ runs: [tailoringRun()] });
        if (path === "/api/workspace/jobs/j1/description") {
          return Promise.resolve({
            id: "j1", title: "Senior Data Analyst", company: "Northwind",
            url: "https://example.com/j/1", description: "Build dashboards.\nOwn KPIs.",
          });
        }
        return Promise.resolve({ ...tailoringRun(), job_id: "j1", ...details });
      });
    }

    it("copies the job description this resume was written for, fetched on click", async () => {
      const written = clipboardWrites();
      serveWithJob({ result: { latex: "x", resume } });
      show();

      const button = await screen.findByRole("button", { name: "Copy JD" });
      expect(api.mock.calls.some(([path]) => String(path).endsWith("/description"))).toBe(false);
      fireEvent.click(button);

      await waitFor(() => expect(written).toHaveLength(1));
      expect(written[0]).toBe(
        "Senior Data Analyst — Northwind\nhttps://example.com/j/1\n\nBuild dashboards.\nOwn KPIs.",
      );
    });

    it("copies the job description and the resume as one block", async () => {
      const written = clipboardWrites();
      apiBlob.mockImplementation((path: string) =>
        Promise.resolve(new Blob([path.endsWith("resume.txt") ? "SAM RIVERA\n\nSUMMARY" : "%PDF-1.4"])),
      );
      serveWithJob({ result: { latex: "x", resume } });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Copy JD + resume" }));

      await waitFor(() => expect(written).toHaveLength(1));
      expect(written[0]).toContain("JOB DESCRIPTION\n\nSenior Data Analyst — Northwind");
      expect(written[0]).toContain("TAILORED RESUME\n\nSAM RIVERA");
      expect(apiBlob).toHaveBeenCalledWith("/api/agent/runs/r1/resume.txt");
    });

    it("offers no JD copy for a run with no saved job, and no pair for a hand-edited one", async () => {
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();
      await screen.findByRole("button", { name: "Copy text" });
      expect(screen.queryByRole("button", { name: "Copy JD" })).toBeNull();

      serveWithJob({ result: { latex: "HAND EDITED", resume, manual_latex_saved: true } });
      show();
      await screen.findAllByRole("button", { name: "Copy JD" });
      expect(screen.queryByRole("button", { name: "Copy JD + resume" })).toBeNull();
    });

    it("withholds the text for a hand-edited resume, as it withholds Word", async () => {
      // No structured document left for the server to flatten, which is the
      // same reason .docx goes.
      serve([tailoringRun()], {
        r1: { ...tailoringRun(), result: { latex: "HAND EDITED", resume, manual_latex_saved: true } },
      });
      show();

      await screen.findByRole("button", { name: "Copy LaTeX" });
      expect(screen.queryByRole("button", { name: "Copy text" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Word (.docx)" })).toBeNull();
    });

    it("copies the run's own LaTeX source without compiling or fetching it", async () => {
      const written = clipboardWrites();
      serve([tailoringRun()], {
        r1: { ...tailoringRun(), result: { latex: "\\documentclass{article}", resume } },
      });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Copy LaTeX" }));

      await waitFor(() => expect(written).toEqual(["\\documentclass{article}"]));
      // The source is already on the page: nothing was compiled for it, and
      // nothing was fetched for it. (`apiBlob` is called — by the PDF preview,
      // which is a different question.)
      expect(apiBlob.mock.calls.flat().some((arg) => String(arg).includes("resume.txt"))).toBe(false);
    });

    it("offers the LaTeX for a hand-edited resume too, where Word is withheld", async () => {
      // The one run whose TeX is the canonical document rather than a
      // by-product, and the one whose structured fields no longer describe it.
      const written = clipboardWrites();
      serve([tailoringRun()], {
        r1: { ...tailoringRun(), result: { latex: "HAND EDITED", resume, manual_latex_saved: true } },
      });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Copy LaTeX" }));

      await waitFor(() => expect(written).toEqual(["HAND EDITED"]));
      expect(screen.queryByRole("button", { name: "Word (.docx)" })).toBeNull();
    });

    it("still saves the file, named like the PDF, when the clipboard is refused", async () => {
      // Converting a download into a copy must not remove the capability it
      // replaced: on an insecure origin there is no clipboard at all.
      noClipboard();
      serve([tailoringRun()], {
        r1: { ...tailoringRun(), result: { latex: "\\documentclass{article}", resume } },
      });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Copy LaTeX" }));

      await waitFor(() => expect(downloadBlob).toHaveBeenCalled());
      const [blob, filename] = downloadBlob.mock.calls.at(-1) as [Blob, string];
      expect(await blob.text()).toBe("\\documentclass{article}");
      expect(filename).toBe("Resume_Sam_Northwind.tex");
    });

    it("saves the text as a .txt when the clipboard is refused", async () => {
      noClipboard();
      apiBlob.mockImplementation((path: string) =>
        Promise.resolve(new Blob([path.endsWith("resume.txt") ? "PLAIN TEXT" : "%PDF-1.4"])),
      );
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Copy text" }));

      await waitFor(() => expect(downloadBlob).toHaveBeenCalled());
      const [blob, filename] = downloadBlob.mock.calls.at(-1) as [Blob, string];
      expect(await blob.text()).toBe("PLAIN TEXT");
      expect(filename).toBe("Resume_Sam_Northwind.txt");
    });
  });


  describe("recording that the resume was sent", () => {
    // The run's own link back to the register. Neither field is on the run
    // row; both come off the application pointing at it, which is why the
    // control disappears entirely when the server does not send them.
    const linkedRun = (status = "tailored") => ({
      ...tailoringRun(),
      job_id: "job-1",
      application_status: status,
      job_url: "https://boards.example.com/northwind/senior-data-analyst",
      result: { latex: "x", resume },
    });

    it("moves the entry to applied and opens that section of the register", async () => {
      serve([tailoringRun()], { r1: linkedRun() });
      show();

      const apply = await screen.findByRole("button", { name: "Mark as applied" });
      // The editor is the default narrow-screen pane. This action used to sit
      // inside the hidden preview pane, making it inaccessible until Preview
      // PDF was selected. The page head is shared by both panes.
      expect(apply.closest("header")).not.toBeNull();
      fireEvent.click(apply);

      await waitFor(() =>
        expect(api).toHaveBeenCalledWith("/api/workspace/jobs/job-1/select", {
          method: "POST",
          // `manual_status_change: false` is load-bearing: true is what clears
          // `tailored_run_id`, which would orphan the resume on screen.
          body: { status: "applied", manual_status_change: false },
        }),
      );
      await waitFor(() =>
        expect(push).toHaveBeenCalledWith("/applications#stage-applied"),
      );
    });

    it("stamps a job already out with an employer instead of offering to send it again", async () => {
      serve([tailoringRun()], { r1: linkedRun("interview") });
      show();

      expect(await screen.findByText("Interview")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Mark as applied" })).toBeNull();
    });

    it("offers nothing when the run has no saved job behind it", async () => {
      // A resume whose register entry has since been deleted. There is nothing
      // to move, and a control that cannot act is worse than no control.
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();

      await screen.findByRole("button", { name: /Professional Summary, click to edit/ });
      expect(screen.queryByRole("button", { name: "Mark as applied" })).toBeNull();
    });

    it("stays on the page and says so when the stage could not be moved", async () => {
      serve([tailoringRun()], { r1: linkedRun() });
      api.mockImplementation((path: string) => {
        if (path === "/api/agent/runs?kind=tailoring") return Promise.resolve({ runs: [tailoringRun()] });
        if (path.startsWith("/api/workspace/jobs/")) return Promise.reject(new Error("Network is down."));
        return Promise.resolve(linkedRun());
      });
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Mark as applied" }));

      expect(await screen.findByText("Network is down.")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Mark as applied" })).toBeInTheDocument();
      expect(push).not.toHaveBeenCalled();
    });

    it("puts it in the head, in place of the run picker, when the link named the run", async () => {
      // /tailor?run=<id> is how the register and the job itself link here. The
      // run is already chosen, so the picker has nothing left to decide, and
      // the step the reader still has to take is the one the head carries.
      searchParams.value = new URLSearchParams("run=r1");
      serve([tailoringRun()], { r1: linkedRun() });
      show();

      const apply = await screen.findByRole("button", { name: "Mark as applied" });
      expect(apply).toBeInTheDocument();
      await waitFor(() => expect(screen.queryByLabelText("Tailoring run")).toBeNull());

      // ONE control, not two. The preview pane gives its copy up rather than
      // repeating the same button under a different scroll position.
      expect(screen.getAllByRole("button", { name: "Mark as applied" })).toHaveLength(1);

      // AND THE PAGE THE APPLICATION IS MADE ON. Applying happens on the
      // employer's site; without this the one screen you sit on while doing it
      // had no way to reach the form. A new tab, because the document behind
      // it may still be being edited.
      const posting = screen.getByRole("link", { name: "Open the posting" });
      expect(posting).toHaveAttribute(
        "href",
        "https://boards.example.com/northwind/senior-data-analyst",
      );
      expect(posting).toHaveAttribute("target", "_blank");

      fireEvent.click(apply);

      await waitFor(() =>
        expect(api).toHaveBeenCalledWith("/api/workspace/jobs/job-1/select", {
          method: "POST",
          body: { status: "applied", manual_status_change: false },
        }),
      );
      await waitFor(() =>
        expect(push).toHaveBeenCalledWith("/applications#stage-applied"),
      );
    });

    it("links to the posting even once the job is already out with an employer", async () => {
      // The stage move is spent, the link is not: a posting you applied to two
      // days ago is the page you go back to when they write to you.
      searchParams.value = new URLSearchParams("run=r1");
      serve([tailoringRun()], { r1: linkedRun("interview") });
      show();

      expect(await screen.findByRole("link", { name: "Open the posting" })).toBeInTheDocument();
      expect(screen.getByText("Interview")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Mark as applied" })).toBeNull();
    });

    it("offers no link for a resume tailored against a pasted description", async () => {
      // The corpus mints `agent://manual-jd/...` for a posting with no page of
      // its own. A link to that is a dead end dressed as a way out.
      searchParams.value = new URLSearchParams("run=r1");
      serve([tailoringRun()], {
        r1: { ...linkedRun(), job_url: "agent://manual-jd/9f2c" },
      });
      show();

      await screen.findByRole("button", { name: "Mark as applied" });
      expect(screen.queryByRole("link", { name: "Open the posting" })).toBeNull();
    });

    it("keeps the run picker when the linked run has neither a job nor a page", async () => {
      // The apply control renders nothing without an entry behind it, and a
      // head with an empty slot and no way back to the other runs is worse
      // than the picker it would have replaced.
      searchParams.value = new URLSearchParams("run=r1");
      serve([tailoringRun()], { r1: { ...tailoringRun(), result: { latex: "x", resume } } });
      show();

      expect(await screen.findByLabelText("Tailoring run")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Mark as applied" })).toBeNull();
    });

    it("offers it for a resume the editor cannot open", async () => {
      // The pre-builder runs are the ones a reader is most likely here to
      // download and be done with.
      serve([tailoringRun()], {
        r1: { ...tailoringRun(), job_id: "job-1", application_status: "tailored", result: { latex: "x" } },
      });
      show();

      expect(
        await screen.findByRole("button", { name: "Mark as applied" }),
      ).toBeInTheDocument();
    });
  });

});
