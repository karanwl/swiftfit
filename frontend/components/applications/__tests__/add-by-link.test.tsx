import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { AddByLink } from "../add-by-link";

const api = vi.hoisted(() => vi.fn());
// THE OCR ENGINE IS MOCKED HERE, not exercised: it is WebAssembly with a 4MB
// language file and it is measured for real against browser screenshots (see
// `lib/ocr.ts`). What these tests are about is what the form does with what
// it returns.
const readScreens = vi.hoisted(() => vi.fn());

// `ApiError` IS PART OF THE MOCK, and leaving it out is not a smaller mock —
// it is a broken one. `lib/paywall.ts` does its own `instanceof ApiError` to
// spot a 402, so a module mock that omits the class makes that check evaluate
// `x instanceof undefined`, which THROWS rather than returning false, and every
// error path in the component dies inside the render.
vi.mock("@/lib/ocr", () => ({ readScreens, MAX_SHOTS: 8, MAX_SHOT_BYTES: 12 * 1024 * 1024 }));

vi.mock("@/lib/api", async (importActual) => {
  const actual = await importActual<typeof import("@/lib/api")>();
  return { api, ApiError: actual.ApiError };
});









function submissions() {
  return api.mock.calls.filter((call) => String(call[0]).includes("/jobs/from-link"));
}


function notOnFile() {
  return Object.assign(new Error("We don't have that posting on file"), {
    status: 422,
    data: { detail: { message: "We don't have that posting on file", can_paste: true } },
  });
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AddByLink />
    </QueryClientProvider>,
  );
}

function openFold() {
  // `RegisterFold` is a native <details>, shut on arrival. jsdom does not
  // toggle it from a click on the summary, so the state is set directly —
  // the disclosure is not what these tests are about.
  const fold = document.querySelector("details");
  if (fold) fold.open = true;
}

function typeLink(value = "https://job-boards.greenhouse.io/acme/jobs/4242") {
  fireEvent.change(screen.getByLabelText("Job link"), { target: { value } });
}

beforeEach(() => {
  api.mockReset();
});

describe("adding a job by link", () => {
  it("asks only for the link, and sends it", async () => {
    api.mockResolvedValue({ applications: [] });
    show();
    openFold();

    typeLink();
    // No description box until the server says it needs one.
    expect(screen.queryByLabelText(/Job description/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() => expect(api).toHaveBeenCalled());
    expect(api.mock.calls).toHaveLength(1);
    const [path, init] = api.mock.calls[0]!;
    expect(path).toBe("/api/workspace/jobs/from-link");
    expect(init.method).toBe("POST");
    expect(init.body.url).toBe("https://job-boards.greenhouse.io/acme/jobs/4242");
  });

  it("saves a bare link without starting tailoring", async () => {
    api.mockResolvedValue({ applications: [{ id: "saved" }], job: { title: "Analyst", company: "Acme" } });
    show();
    openFold();
    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save job" }));

    await waitFor(() => expect(api).toHaveBeenCalledTimes(1));
    expect(api.mock.calls[0]![0]).toBe("/api/workspace/jobs/from-link/save");
    expect(api.mock.calls[0]![1].body.url).toContain("/acme/jobs/4242");
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(
      "Saved Analyst at Acme. Tailor it whenever you're ready.",
    ));
    expect((screen.getByLabelText("Job link") as HTMLInputElement).value).toBe("");
  });

  it("locks both actions during a save without tailoring", async () => {
    let finish!: (data: unknown) => void;
    api.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    show();
    openFold();
    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save job" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save and tailor" })).toBeDisabled());
    expect(api).toHaveBeenCalledTimes(1);
    finish({ applications: [] });
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Tailor it whenever you're ready."));
  });

  it("offers the same paste recovery when saving a link fails", async () => {
    api.mockRejectedValue(notOnFile());
    show();
    openFold();
    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save job" }));
    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());
    expect(screen.getByRole("alert")).toHaveTextContent(/paste the description/);
    expect(screen.getByRole("button", { name: "Save job" })).toBeDisabled();
  });

  it("asks for role and company when a saved link has no identifiable header", async () => {
    api.mockRejectedValue(Object.assign(new Error("missing name"), {
      status: 422,
      data: { detail: { can_paste: true, needs_facts: true,
        reason: "the role title or hiring company was missing" } },
    }));
    show();
    openFold();
    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save job" }));
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(
      "Enter the role title and hiring company below",
    ));
    expect(screen.getByLabelText("Role title")).toBeTruthy();
    expect(screen.getByLabelText("Company")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Role title"), { target: { value: "Engineer" } });
    fireEvent.change(screen.getByLabelText("Company"), { target: { value: "Acme" } });
    expect(screen.getByRole("button", { name: "Save job" })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: "Save and tailor" })).toBeDisabled();
  });

  it("will not send an empty link", () => {
    show();
    openFold();

    expect(screen.getByRole("button", { name: "Save and tailor" })).toBeDisabled();
  });

  it("opens the paste box when we do not hold that posting", async () => {
    api.mockRejectedValue(notOnFile());
    show();
    openFold();

    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // The box appears, and so do the two optional name fields — a posting we
    // have never seen has no name but the one the user gives it.
    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());
    expect(screen.getByLabelText("Role title (optional)")).toBeTruthy();
    expect(screen.getByLabelText("Company (optional)")).toBeTruthy();
  });

  it("does not open the paste box for a refusal pasting cannot answer", async () => {
    // Same status, no flag: FastAPI's own 422 for a malformed body. Keying on
    // the status alone would offer a description box for a broken request.
    api.mockRejectedValue(Object.assign(new Error("nope"), { status: 422, data: {} }));
    show();
    openFold();

    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() => expect(api).toHaveBeenCalled());
    expect(screen.queryByLabelText(/Job description/)).toBeNull();
  });

  it("holds the description back until it is long enough to tailor against", async () => {
    api.mockRejectedValue(notOnFile());
    show();
    openFold();
    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));
    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());

    const submit = () => screen.getByRole("button", { name: "Save and tailor" });
    fireEvent.change(screen.getByLabelText(/Job description/), { target: { value: "Hiring!" } });
    expect(submit()).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/Job description/), {
      target: { value: "We need a data analyst who can do many things well. ".repeat(4) },
    });
    expect(submit()).not.toBeDisabled();
  });

  it("sends the pasted description with the name the user gave it", async () => {
    api.mockRejectedValueOnce(notOnFile()).mockResolvedValueOnce({ applications: [] });
    show();
    openFold();
    typeLink("https://careers.example.com/roles/staff-engineer");
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));
    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());

    fireEvent.change(screen.getByLabelText(/Job description/), {
      target: { value: "We need a staff engineer who can do many things well. ".repeat(4) },
    });
    fireEvent.change(screen.getByLabelText("Role title (optional)"), {
      target: { value: "Staff Engineer" },
    });
    fireEvent.change(screen.getByLabelText("Company (optional)"), {
      target: { value: "Example Inc" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    const body = api.mock.calls[1]![1].body;
    expect(body.title).toBe("Staff Engineer");
    expect(body.company).toBe("Example Inc");
    expect(body.description).toContain("staff engineer");
  });

  it("writes the returned register straight into the cache", async () => {
    const register = { applications: [{ id: "a1", status: "tailored" }] };
    api.mockResolvedValue(register);
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    render(
      <QueryClientProvider client={client}>
        <AddByLink />
      </QueryClientProvider>,
    );
    openFold();

    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // The entry is on screen this render rather than after a refetch — which is
    // what makes the row appear already saying "Writing…".
    await waitFor(() =>
      expect(client.getQueryData(["applications"])).toEqual(register),
    );
  });

  it("clears the form after a save so the next job starts clean", async () => {
    api.mockResolvedValue({ applications: [] });
    show();
    openFold();

    typeLink();
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() =>
      expect((screen.getByLabelText("Job link") as HTMLInputElement).value).toBe(""),
    );
    // And the fold is still open: somebody adding one job often has three.
    expect(document.querySelector("details")?.open).toBe(true);
  });
});

describe("reading the posting instead of asking for it", () => {
  function unreadable(reason = "the posting returned HTTP 404") {
    return Object.assign(new Error("We couldn't read that page"), {
      status: 422,
      data: { detail: { message: `We couldn't read that page — ${reason}.`, reason, can_paste: true } },
    });
  }

  it("says what it is doing while it opens the page", async () => {
    let settle: (value: unknown) => void = () => {};
    api.mockReturnValue(new Promise((resolve) => { settle = resolve; }));
    show();
    openFold();
    typeLink();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // A bare link means a request to the posting's own page, which is a wait
    // the user should be able to read rather than guess at.
    await waitFor(() => expect(screen.getByRole("button", { name: /Reading the posting/ })).toBeTruthy());
    settle({ applications: [] });
  });

  it("never sends a description the user was not asked for", async () => {
    api.mockResolvedValue({ applications: [], known: false, description_source: "fetched" });
    show();
    openFold();
    typeLink();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() => expect(api).toHaveBeenCalled());
    expect(api.mock.calls[0]![1].body.description).toBe("");
  });

  it("confirms what was added and where the text came from", async () => {
    api.mockResolvedValue({
      applications: [],
      known: false,
      description_source: "fetched",
      job: { title: "Staff Engineer", company: "Example Inc" },
    });
    show();
    openFold();
    typeLink();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // The form empties on success, so this line is the only evidence on screen
    // that the button did anything.
    await waitFor(() =>
      expect(screen.getByText("Read the posting. Tailoring for Staff Engineer at Example Inc.")).toBeTruthy(),
    );
  });

  it("says so when the posting was one we already held", async () => {
    api.mockResolvedValue({
      applications: [],
      known: true,
      description_source: "corpus",
      job: { title: "Senior Data Analyst", company: "Acme Corporation" },
    });
    show();
    openFold();
    typeLink();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() =>
      expect(screen.getByText(/we already had this posting/)).toBeTruthy(),
    );
  });

  it("passes on the reason a page could not be read", async () => {
    api.mockRejectedValue(unreadable("the posting returned HTTP 404"));
    show();
    openFold();
    typeLink();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // A dead link deserves to be recognised as a dead link, not answered by
    // the user copying out a posting that is gone.
    await waitFor(() => expect(screen.getByText(/HTTP 404/)).toBeTruthy());
    expect(screen.getByLabelText(/Job description/)).toBeTruthy();
  });

  it("drops a description when the link it was copied for changes", async () => {
    api.mockRejectedValueOnce(unreadable()).mockResolvedValueOnce({ applications: [] });
    show();
    openFold();
    typeLink("https://careers.example.com/roles/one");
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));
    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());
    fireEvent.change(screen.getByLabelText(/Job description/), {
      target: { value: "We need a staff engineer who can do many things well. ".repeat(4) },
    });

    // A different job now. The text on screen belongs to the previous one.
    typeLink("https://careers.example.com/roles/two");

    expect(screen.queryByLabelText(/Job description/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));
    await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    expect(api.mock.calls[1]![1].body.description).toBe("");
    expect(api.mock.calls[1]![1].body.url).toBe("https://careers.example.com/roles/two");
  });

  it("keeps the box, and the typed text, when the same link fails twice", async () => {
    api.mockRejectedValue(unreadable());
    show();
    openFold();
    typeLink("https://careers.example.com/roles/one");
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));
    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());
    fireEvent.change(screen.getByLabelText(/Job description/), {
      target: { value: "We need a staff engineer who can do many things well. ".repeat(4) },
    });

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
    expect((screen.getByLabelText(/Job description/) as HTMLTextAreaElement).value).toContain(
      "staff engineer",
    );
  });
});

describe("a site that refuses servers", () => {
  function closed(site = "Indeed") {
    return Object.assign(new Error("We couldn't read that page"), {
      status: 422,
      data: {
        detail: {
          message: `We couldn't read that page — ${site} does not let us open its pages.`,
          reason: `${site} does not let us open its pages`,
          can_paste: true,
          site,
        },
      },
    });
  }

  it("asks for the whole page, not the description", async () => {
    api.mockRejectedValue(closed("Indeed"));
    show();
    openFold();
    typeLink("https://ca.indeed.com/viewjob?jk=8f0e9a1b2c3d4e5f");

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // Indeed's robots.txt disallows /viewjob and its edge answers 403. The
    // honest ask is the one thing a person on the page can do in two
    // keystrokes — and the server picks the posting out of what arrives.
    await waitFor(() => expect(screen.getByLabelText(/The whole page/)).toBeTruthy());
    expect(screen.getByText(/Indeed doesn't let us open its pages, but you can/)).toBeTruthy();
    expect(screen.getByText(/copy the page instead/)).toBeTruthy();
    expect(screen.queryByLabelText(/^Job description/)).toBeNull();
  });

  it("sends the page through as the description", async () => {
    api.mockRejectedValueOnce(closed()).mockResolvedValueOnce({ applications: [] });
    show();
    openFold();
    typeLink("https://ca.indeed.com/viewjob?jk=8f0e9a1b2c3d4e5f");
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));
    await waitFor(() => expect(screen.getByLabelText(/The whole page/)).toBeTruthy());

    const page = "Skip to main content\nHome\nFull job description\n" + "We need an analyst. ".repeat(10);
    fireEvent.change(screen.getByLabelText(/The whole page/), { target: { value: page } });
    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    // SELECTED BY PATH: a refused link also asks the resolver whether we
    // already hold the posting, so the submit is not simply call 2.
    await waitFor(() => expect(submissions()).toHaveLength(2));
    expect(submissions()[1]![1].body.description).toBe(page.trim());
  });

  it("goes back to asking for a description for an ordinary refusal", async () => {
    api.mockRejectedValue(
      Object.assign(new Error("x"), {
        status: 422,
        data: { detail: { reason: "the posting returned HTTP 404", can_paste: true, site: "" } },
      }),
    );
    show();
    openFold();
    typeLink();

    fireEvent.click(screen.getByRole("button", { name: "Save and tailor" }));

    await waitFor(() => expect(screen.getByLabelText(/^Job description/)).toBeTruthy());
    expect(screen.queryByLabelText(/The whole page/)).toBeNull();
  });
});

describe("on a phone", () => {
  const LONG = "We are hiring a data analyst to own reporting across the business. ".repeat(4).trim();
  let clipboardText = "";
  const matchMediaWas = window.matchMedia;

  beforeEach(() => {
    window.sessionStorage.clear();
    // A coarse pointer with no hover is what the form takes to mean "phone".
    window.matchMedia = ((query: string) =>
      ({ matches: /hover: none/.test(query), media: query } as MediaQueryList)) as typeof window.matchMedia;
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { readText: async () => clipboardText },
    });
  });

  afterEach(() => {
    window.matchMedia = matchMediaWas;
  });

  it("offers a Paste button, and a pasted link fills the link", async () => {
    clipboardText = "https://jobs.lever.co/acme/1";
    show();
    openFold();

    fireEvent.click(await screen.findByRole("button", { name: "Paste" }));

    await waitFor(() =>
      expect((screen.getByLabelText("Job link") as HTMLInputElement).value).toBe("https://jobs.lever.co/acme/1"),
    );
  });

  it("a pasted posting goes in the box under the link already there", async () => {
    // The iPhone's Indeed route: no share target, no bookmarks bar — copy the
    // description on the page, come back, tap Paste.
    clipboardText = LONG;
    show();
    openFold();
    typeLink("https://ca.indeed.com/viewjob?jk=abc");

    fireEvent.click(await screen.findByRole("button", { name: "Paste" }));

    await waitFor(() => expect(screen.getByLabelText(/Job description/)).toBeTruthy());
    expect((screen.getByLabelText(/Job description/) as HTMLTextAreaElement).value).toBe(LONG);
    expect(screen.getByRole("button", { name: "Save and tailor" })).not.toBeDisabled();
  });

});
