import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { DataExportSettings } from "../data-export";

const apiBlob = vi.hoisted(() => vi.fn());
const downloadBlob = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api", () => ({ apiBlob }));
vi.mock("@/lib/download", () => ({ downloadBlob }));

afterEach(() => {
  apiBlob.mockReset();
  downloadBlob.mockReset();
});

describe("downloading your data", () => {
  it("fetches the ZIP and saves it under a dated name", async () => {
    const blob = new Blob(["zip"]);
    apiBlob.mockResolvedValue(blob);
    render(<DataExportSettings />);

    fireEvent.click(screen.getByRole("button", { name: "Download my data" }));
    await waitFor(() => expect(downloadBlob).toHaveBeenCalled());
    expect(apiBlob).toHaveBeenCalledWith("/api/workspace/export.zip");
    expect(downloadBlob.mock.calls[0]?.[0]).toBe(blob);
    expect(downloadBlob.mock.calls[0]?.[1]).toMatch(/^swiftfit-export-\d{4}-\d{2}-\d{2}\.zip$/);
    expect(await screen.findByText(/Saved to your downloads/)).toBeInTheDocument();
  });

  it("shows that it is working, and cannot be pressed twice", async () => {
    apiBlob.mockReturnValue(new Promise(() => {}));
    render(<DataExportSettings />);

    fireEvent.click(screen.getByRole("button", { name: "Download my data" }));
    expect(await screen.findByRole("button", { name: /Preparing/ })).toBeDisabled();
    expect(apiBlob).toHaveBeenCalledTimes(1);
  });

  it("reports a failure and lets the person try again", async () => {
    apiBlob.mockRejectedValue(new Error("You've just downloaded your data."));
    render(<DataExportSettings />);

    fireEvent.click(screen.getByRole("button", { name: "Download my data" }));
    expect(await screen.findByText(/You've just downloaded your data/)).toBeInTheDocument();
    expect(downloadBlob).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Download my data" })).toBeEnabled();
  });
});
