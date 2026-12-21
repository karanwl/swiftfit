import "@testing-library/jest-dom/vitest";










class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver ??= ResizeObserverStub as unknown as typeof ResizeObserver;
// GUARDED, because not every test file runs in jsdom. A server route handler
// is tested with `// @vitest-environment node` — multipart file parsing does
// not work under jsdom at all, since undici builds each part with the global
// `File` (jsdom's) and then asserts it is its own — and there `Element` does
// not exist. Without the guard this line throws before any such test loads.
if (typeof globalThis.Element !== "undefined") {
  globalThis.Element.prototype.scrollIntoView ??= function scrollIntoView() {};
}










globalThis.matchMedia ??= ((query: string) => ({
  matches: /min-width:\s*(0|[0-9]{1,4})px/.test(query),
  media: query,
  onchange: null,
  addEventListener: () => {},
  removeEventListener: () => {},
  addListener: () => {},
  removeListener: () => {},
  dispatchEvent: () => false,
})) as unknown as typeof matchMedia;
























class MemoryStorage implements Storage {
  #entries = new Map<string, string>();

  get length(): number {
    return this.#entries.size;
  }

  key(index: number): string | null {
    return [...this.#entries.keys()][index] ?? null;
  }

  getItem(key: string): string | null {
    return this.#entries.get(String(key)) ?? null;
  }

  setItem(key: string, value: string): void {
    this.#entries.set(String(key), String(value));
  }

  removeItem(key: string): void {
    this.#entries.delete(String(key));
  }

  clear(): void {
    this.#entries.clear();
  }
}

for (const name of ["localStorage", "sessionStorage"] as const) {
  const existing = (() => {
    try {
      return globalThis[name] as Storage | undefined;
    } catch {
      return undefined; // jsdom throws for opaque origins rather than returning undefined
    }
  })();
  if (existing && typeof existing.getItem === "function") continue;
  Object.defineProperty(globalThis, name, {
    value: new MemoryStorage(),
    configurable: true,
    writable: true,
  });
}
