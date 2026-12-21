// The register's search box: a substring match over the words a person
// remembers a saved job by. Client-side, on a list that is at most a few
// hundred rows, so it runs on every keystroke with no debounce and no request.

export interface Searchable {
  status?: string;
  notes?: string;
  job?: {
    title?: string;
    company?: string;
    location?: string;
  } | null;
}

// Folded so that "café" finds "cafe" and "Zürich" finds "zurich" — a company
// name is the field most likely to carry a mark the searcher will not type.
function fold(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase();
}

export function normalizeQuery(query: string): string[] {
  return fold(query).split(/\s+/).filter(Boolean);
}

// Every term must appear somewhere; a term may appear in a different field
// from the others, so "northwind analyst" finds an analyst role at Northwind.
export function matchesQuery(app: Searchable, query: string): boolean {
  const terms = normalizeQuery(query);
  if (terms.length === 0) return true;
  const haystack = fold(
    [app.job?.title, app.job?.company, app.job?.location, app.status, app.notes]
      .filter(Boolean)
      .join(" \n "),
  );
  return terms.every((term) => haystack.includes(term));
}
