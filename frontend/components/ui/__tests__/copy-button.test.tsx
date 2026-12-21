import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CopyButton } from "../copy-button";

// The button exists because most applications end in a textarea, not an
// upload. What matters is that the resume reaches the clipboard, and that a
// browser refusing the clipboard does not leave the reader with no way to get
// the document at all.

function setClipboard(value: { writeText: (text: string) => Promise<void> } | undefined) {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value });
}

afterEach(() => {
  setClipboard(undefined);
});

describe("the copy button", () => {
  it("puts the text on the clipboard and says so", async () => {
    let written = "";
    setClipboard({ writeText: async (text) => { written = text; } });
    render(<CopyButton getText={() => "RESUME BODY"} label="Copy text" />);

    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy());
    expect(written).toBe("RESUME BODY");
  });

  it("resolves the text on click, not on render", () => {
    const getText = vi.fn(() => "body");
    setClipboard({ writeText: async () => {} });
    render(<CopyButton getText={getText} label="Copy text" />);

    // The text can be a network round trip; nothing should fetch a resume
    // nobody has asked for.
    expect(getText).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));
    expect(getText).toHaveBeenCalledOnce();
  });

  it("awaits a text that arrives over the network", async () => {
    let written = "";
    setClipboard({ writeText: async (text) => { written = text; } });
    render(<CopyButton getText={async () => "FROM THE SERVER"} label="Copy text" />);

    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));

    await waitFor(() => expect(written).toBe("FROM THE SERVER"));
  });

  it("saves the file when the browser has no clipboard at all", async () => {
    // An insecure origin: the property is undefined rather than a throwing
    // stub. Replacing a download with a copy must not remove the download.
    setClipboard(undefined);
    const saved: string[] = [];
    render(
      <CopyButton
        getText={() => "RESUME BODY"}
        label="Copy LaTeX"
        savedLabel="Saved as .tex"
        onFallback={(text) => saved.push(text)}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Copy LaTeX" }));

    await waitFor(() => expect(saved).toEqual(["RESUME BODY"]));
    // AND IT SAYS WHICH ONE HAPPENED. Silently saving a file when somebody
    // asked for a copy is worse than either outcome on its own.
    expect(screen.getByRole("button", { name: "Saved as .tex" })).toBeTruthy();
  });

  it("saves the file when the clipboard write is refused", async () => {
    setClipboard({ writeText: async () => { throw new Error("denied"); } });
    const saved: string[] = [];
    render(<CopyButton getText={() => "BODY"} label="Copy" onFallback={(t) => saved.push(t)} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() => expect(saved).toEqual(["BODY"]));
  });

  it("reports which route the resume actually left by", async () => {
    const routes: string[] = [];
    setClipboard({ writeText: async () => { throw new Error("denied"); } });
    const { unmount } = render(
      <CopyButton getText={() => "BODY"} label="Copy" onFallback={() => {}} onDone={(r) => routes.push(r)} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(routes).toEqual(["fallback"]));
    unmount();

    setClipboard({ writeText: async () => {} });
    render(<CopyButton getText={() => "BODY"} label="Copy" onDone={(r) => routes.push(r)} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(routes).toEqual(["fallback", "clipboard"]));
  });

  it("says nothing left the page when it could not be fetched", async () => {
    setClipboard({ writeText: async () => {} });
    const problems: string[] = [];
    const routes: string[] = [];
    render(
      <CopyButton
        getText={async () => { throw new Error("The run has no resume."); }}
        label="Copy text"
        onError={(m) => problems.push(m)}
        onDone={(r) => routes.push(r)}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));

    await waitFor(() => expect(problems).toEqual(["The run has no resume."]));
    expect(routes).toEqual([]);
    expect(screen.getByRole("button", { name: "Could not copy" })).toBeTruthy();
  });

  it("refuses an empty document rather than clearing the clipboard", async () => {
    let written: string | null = null;
    setClipboard({ writeText: async (text) => { written = text; } });
    const problems: string[] = [];
    render(<CopyButton getText={() => ""} label="Copy text" onError={(m) => problems.push(m)} />);

    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));

    await waitFor(() => expect(problems.length).toBe(1));
    expect(written).toBeNull();
  });

  it("announces the outcome to a screen reader", async () => {
    setClipboard({ writeText: async () => {} });
    render(<CopyButton getText={() => "BODY"} label="Copy text" />);

    fireEvent.click(screen.getByRole("button", { name: "Copy text" }));

    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Copied"));
  });
});
