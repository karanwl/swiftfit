import { describe, expect, it } from "vitest";
import { matchesQuery, normalizeQuery } from "../search-query";

const app = {
  status: "applied",
  notes: "Referred by Sam",
  job: { title: "Senior Data Analyst", company: "Northwind Traders", location: "Zürich, CH" },
};

describe("matchesQuery", () => {
  it("matches any field, case-insensitively, on a substring", () => {
    expect(matchesQuery(app, "north")).toBe(true);
    expect(matchesQuery(app, "ANALYST")).toBe(true);
    expect(matchesQuery(app, "applied")).toBe(true);
    expect(matchesQuery(app, "sam")).toBe(true);
    expect(matchesQuery(app, "acme")).toBe(false);
  });

  it("requires every term, but lets them land in different fields", () => {
    expect(matchesQuery(app, "northwind analyst")).toBe(true);
    expect(matchesQuery(app, "northwind engineer")).toBe(false);
  });

  it("ignores accents the searcher will not type", () => {
    expect(matchesQuery(app, "zurich")).toBe(true);
  });

  it("treats blank input as no filter and survives a missing job", () => {
    expect(matchesQuery(app, "   ")).toBe(true);
    expect(matchesQuery({ status: "interested", job: null }, "north")).toBe(false);
    expect(normalizeQuery("  Data   Analyst ")).toEqual(["data", "analyst"]);
  });
});
