import { describe, expect, it } from "vitest";
import { apiBase, publicUrl } from "@/lib/api";

// The UI is served by the same process as the API, so every call is
// same-origin: there is no proxy and no configured backend host.
describe("same-origin API", () => {
  it("has no base to prepend", () => {
    expect(apiBase()).toBe("");
  });

  it("leaves a path, and its query string, exactly as given", () => {
    expect(publicUrl("/api/agent/runs/1/resume.pdf?token=a&b=c")).toBe("/api/agent/runs/1/resume.pdf?token=a&b=c");
  });
});
