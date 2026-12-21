/* The editable rulebook. Three things have to hold here that the backend cannot
   enforce on its own: the built-in text must never appear, a save must not blank
   the rest of the settings object it shares a PUT with, and loading a saved
   prompt must not commit it. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { TailoringPromptSettings } from "@/components/settings/tailoring-prompt";
import { api } from "@/lib/api";

vi.mock("@/lib/api", () => ({ api: vi.fn(), apiBase: () => "" }));
const mocked = vi.mocked(api);

const PASS_PREVIEW = {
  status: "pass",
  summary: "Your prompt returned a resume in the shape the app renders.",
  problems: [] as string[],
  warnings: [] as string[],
  preview: null,
  fixture: { resume: "", job_description: "" },
};

const SETTINGS = {
  base_resume: "Jordan Avery\nOperations Coordinator",
  llm_config: { provider: "anthropic" },
  tailoring_prompt: "",
  tailoring_prompt_is_custom: false,
  tailoring_prompt_warnings: [] as string[],
  tailoring_prompt_max_chars: 24000,
  tailoring_prompt_max_presets: 20,
};

const PRESETS_PATH = "/api/settings/tailoring-prompt/presets";
const NO_PRESETS = { presets: [] as unknown[], max_presets: 20 };

/** Settings plus an empty preset list, which is what most tests want. */
function base(path: string) {
  return path === PRESETS_PATH ? NO_PRESETS : SETTINGS;
}

function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TailoringPromptSettings />
    </QueryClientProvider>,
  );
}

async function openEditor() {
  show();
  fireEvent.click(await screen.findByText("Tailoring instructions"));
  return (await screen.findByRole("textbox", { name: /Your instructions/ })) as HTMLTextAreaElement;
}

function type(box: HTMLTextAreaElement, value: string) {
  fireEvent.change(box, { target: { value } });
}

function promptBox() {
  return screen.getByRole("textbox", { name: /Your instructions/ }) as HTMLTextAreaElement;
}

function press(name: RegExp | string) {
  fireEvent.click(screen.getByRole("button", { name }));
}

beforeEach(() => mocked.mockReset());

it("opens empty and never shows the built-in rulebook", async () => {
  mocked.mockImplementation(async (path: string) => base(path));

  const box = await openEditor();

  expect(box.value).toBe("");
  expect(screen.getByText(/using the built-in instructions/)).toBeInTheDocument();
  // The placeholder has to say what empty MEANS. An uncaptioned blank box reads
  // as "you have no instructions", which is the opposite of what is true.
  expect(box.placeholder).toMatch(/built-in instructions/);
});

it("reverts to the built-in rules by emptying the box, not by pasting ours in", async () => {
  // This is what keeps the default out of the browser, and what keeps a
  // reverted account tracking our rulebook as it improves.
  mocked.mockImplementation(async (path: string) =>
    path === PRESETS_PATH ? NO_PRESETS : { ...SETTINGS, tailoring_prompt: "My rules.", tailoring_prompt_is_custom: true },
  );
  const box = await openEditor();
  expect(box.value).toBe("My rules.");

  press(/Use built-in instructions/);
  expect(promptBox().value).toBe("");

  press("Save");
  await waitFor(() => {
    const put = mocked.mock.calls.find(([p, o]) => p === "/api/settings" && o?.method === "PUT");
    expect((put?.[1]?.body as { tailoring_prompt: string }).tailoring_prompt).toBe("");
  });
});

it("loads the user's own rules once they have some", async () => {
  mocked.mockImplementation(async (path: string) =>
    path === PRESETS_PATH
      ? NO_PRESETS
      : { ...SETTINGS, tailoring_prompt: "My rules. Put the number last.", tailoring_prompt_is_custom: true },
  );

  const box = await openEditor();

  expect(box.value).toBe("My rules. Put the number last.");
  expect(screen.getByText("Custom")).toBeInTheDocument();
});

it("sends the rest of the settings object back with the prompt", async () => {
  // PUT /api/settings is a whole-object write: a body carrying only the prompt
  // would blank the stored resume and the model config along with it.
  mocked.mockImplementation(async (path: string) => base(path));
  const box = await openEditor();

  type(box, "My rules.");
  press("Save");

  await waitFor(() => {
    const put = mocked.mock.calls.find(([p, o]) => p === "/api/settings" && o?.method === "PUT");
    expect(put?.[1]?.body).toEqual({
      base_resume: SETTINGS.base_resume,
      llm_config: SETTINGS.llm_config,
      tailoring_prompt: "My rules.",
    });
  });
});

it("tests the draft in the box, not the saved prompt", async () => {
  // The point of the button is to find out BEFORE committing, so it has to
  // carry the unsaved text.
  mocked.mockImplementation(async (path: string) =>
    path === "/api/settings/tailoring-prompt/preview" ? PASS_PREVIEW : base(path),
  );
  const box = await openEditor();

  type(box, "Untested rules.");
  press(/Test on a sample job/);

  await waitFor(() => {
    const post = mocked.mock.calls.find(([path]) => path === "/api/settings/tailoring-prompt/preview");
    expect(post?.[1]?.body).toEqual({ tailoring_prompt: "Untested rules." });
  });
});

it("shows what the test run actually wrote, not just that it parsed", async () => {
  mocked.mockImplementation(async (path: string) =>
    path === "/api/settings/tailoring-prompt/preview"
      ? {
          status: "pass",
          summary: "Your prompt returned a resume in the shape the app renders.",
          problems: [],
          warnings: [],
          preview: {
            name: "Jordan Avery",
            summary: "Built the reporting this team is hiring for.",
            role_count: 2,
            bullet_count: 5,
            skill_groups: ["Reporting"],
            first_role: { title: "Coordinator", company: "Northline", bullets: ["Rebuilt the report."] },
          },
          fixture: { resume: "", job_description: "" },
        }
      : base(path),
  );

  const box = await openEditor();
  type(box, "My rules.");
  press(/Test on a sample job/);

  expect(await screen.findByText("Valid")).toBeInTheDocument();
  expect(screen.getByText(/2 roles, 5 bullets/)).toBeInTheDocument();
  expect(screen.getByText("Built the reporting this team is hiring for.")).toBeInTheDocument();
  expect(screen.getByText("Rebuilt the report.")).toBeInTheDocument();
});

it("names the schema problems when the prompt returns the wrong shape", async () => {
  mocked.mockImplementation(async (path: string) =>
    path === "/api/settings/tailoring-prompt/preview"
      ? {
          status: "fail",
          summary: "Your prompt returned output the app cannot turn into a resume.",
          problems: ["`resume.experience` is a string, not an array."],
          warnings: [],
          preview: null,
          fixture: { resume: "", job_description: "" },
        }
      : base(path),
  );

  const box = await openEditor();
  type(box, "Write it as prose.");
  press(/Test on a sample job/);

  expect(await screen.findByText("Invalid")).toBeInTheDocument();
  expect(screen.getByText("`resume.experience` is a string, not an array.")).toBeInTheDocument();
});

/* ── Saved prompts ──────────────────────────────────────────────────────── */

const TWO_PRESETS = {
  presets: [
    { id: 1, name: "Career change", body: "Lead with transferable evidence.", updated_at: null },
    { id: 2, name: "Long form", body: "Two pages. Keep every role.", updated_at: null },
  ],
  max_presets: 20,
};

function withPresets(overrides: Partial<typeof SETTINGS> = {}) {
  return async (path: string) =>
    path === PRESETS_PATH ? TWO_PRESETS : { ...SETTINGS, ...overrides };
}

it("lists saved prompts and loads one into the editor", async () => {
  mocked.mockImplementation(withPresets());
  const box = await openEditor();

  fireEvent.click(screen.getByRole("button", { name: "Long form" }));

  expect(promptBox().value).toBe("Two pages. Keep every role.");
  expect(box).toBe(promptBox());
});

it("loading a saved prompt does not save it", async () => {
  // Trying one on has to cost nothing, or the switcher is a trap: the whole
  // point is to compare two rulebooks before committing to either.
  mocked.mockImplementation(withPresets());
  await openEditor();

  fireEvent.click(screen.getByRole("button", { name: "Career change" }));

  await waitFor(() => expect(promptBox().value).toBe("Lead with transferable evidence."));
  expect(mocked.mock.calls.some(([p, o]) => p === "/api/settings" && o?.method === "PUT")).toBe(false);
});

it("saves the edited text under a name", async () => {
  mocked.mockImplementation(withPresets());
  const box = await openEditor();

  type(box, "My own rules, at length.");
  fireEvent.change(screen.getByRole("textbox", { name: /Save these instructions as/ }), {
    target: { value: "  Terse  " },
  });
  press("Save as");

  await waitFor(() => {
    const put = mocked.mock.calls.find(([p, o]) => p === PRESETS_PATH && o?.method === "PUT");
    expect(put?.[1]?.body).toEqual({ name: "Terse", body: "My own rules, at length." });
  });
});

it("says when a name would overwrite an existing saved prompt", async () => {
  mocked.mockImplementation(withPresets());
  const box = await openEditor();

  type(box, "Different rules now.");
  fireEvent.change(screen.getByRole("textbox", { name: /Save these instructions as/ }), {
    target: { value: "Long form" },
  });

  expect(screen.getByText(/already exists — saving replaces it/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Overwrite" })).toBeInTheDocument();
});

it("will not save the built-in instructions under a name", async () => {
  // An empty editor means "use the built-in rules". There is nothing of the
  // user's to save, and a preset holding "" would revert them on load.
  mocked.mockImplementation(withPresets());
  await openEditor();

  fireEvent.change(screen.getByRole("textbox", { name: /Save these instructions as/ }), {
    target: { value: "Empty" },
  });

  expect(screen.getByRole("button", { name: "Save as" })).toBeDisabled();
});

it("deletes a saved prompt by id", async () => {
  mocked.mockImplementation(withPresets());
  await openEditor();

  fireEvent.click(screen.getByRole("button", { name: "Delete saved prompt Long form" }));

  await waitFor(() =>
    expect(
      mocked.mock.calls.some(([p, o]) => p === `${PRESETS_PATH}/2` && o?.method === "DELETE"),
    ).toBe(true),
  );
});
