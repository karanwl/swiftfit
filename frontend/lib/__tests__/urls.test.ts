import { describe, expect, it } from "vitest";
import { httpUrl } from "@/lib/urls";

describe("httpUrl", () => {
  it("passes a real posting url through untouched", () => {
    for (const url of [
      "https://boards.greenhouse.io/acme/jobs/1",
      "http://careers.example.com/j/2?src=a",
      "https://example.com/j/3#apply",
    ]) {
      expect(httpUrl(url)).toBe(url);
    }
  });

  it("rejects every scheme that can execute", () => {
    /* A blocklist forgets `data:` and `vbscript:`, and browsers tolerate mixed
       case in a scheme — which is why this parses rather than pattern-matches. */
    for (const hostile of [
      "javascript:alert(1)",
      "JavaScript:alert(1)",
      "  javascript:alert(1)",
      "data:text/html,<script>alert(1)</script>",
      "vbscript:msgbox(1)",
      "file:///etc/passwd",
    ]) {
      expect(httpUrl(hostile)).toBe("");
    }
  });

  it("returns empty for nothing at all, so callers can fall back", () => {
    for (const empty of ["", "   ", null, undefined, "not a url"]) {
      expect(httpUrl(empty)).toBe("");
    }
  });

  it("does not resolve a relative path into a same-origin link", () => {
    /* Relative input is not a posting url; treating it as one would point the
       row at our own app with a path the corpus chose. */
    expect(httpUrl("/companies/acme/jobs/1")).toBe("");
    expect(httpUrl("//evil.example.com/j/1")).toBe("");
  });
});
