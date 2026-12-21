import { describe, expect, it, vi, afterEach } from "vitest";









async function freshApi() {
  vi.resetModules();
  process.env.NEXT_PUBLIC_API_BASE = "https://api.example.com";
  const mod = await import("@/lib/api");
  return mod;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

function jsonResponse(body: unknown, status: number) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("ApiError from a failed request", () => {
  it("reads the message out of a structured detail", async () => {
    const { api } = await freshApi();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        jsonResponse(
          {
            detail: {
              message: "Your free trial has ended.",
              reason: "trial_days_exhausted",
              resumes_left: 0,
            },
          },
          402,
        ),
      ),
    );

    await expect(api("/api/workspace/jobs/search", { method: "POST" })).rejects.toThrow(
      "Your free trial has ended.",
    );
  });

  it("keeps the status so a 402 is distinguishable from a 403", async () => {
    const { api, ApiError } = await freshApi();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: { message: "pay up" } }, 402)),
    );

    await api("/api/workspace/jobs/search", { method: "POST" }).then(
      () => expect.unreachable("should have thrown"),
      (error: unknown) => {
        expect(error).toBeInstanceOf(ApiError);
        expect((error as InstanceType<typeof ApiError>).status).toBe(402);
      },
    );
  });

  it("still reads a plain string detail", async () => {
    const { api } = await freshApi();
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(jsonResponse({ detail: "Confirm your email address." }, 403)),
    );

    await expect(api("/api/workspace/jobs/search", { method: "POST" })).rejects.toThrow(
      "Confirm your email address.",
    );
  });

  it("falls back to the status when there is no detail at all", async () => {
    const { api } = await freshApi();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({}, 500)));

    await expect(api("/api/workspace/jobs/search", { method: "POST" })).rejects.toThrow(/500|Internal/);
  });

  it("keeps an HTTP error when its JSON body is null", async () => {
    const { api, apiBlob } = await freshApi();
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => jsonResponse(null, 500)));
    for (const send of [() => api("/api/workspace/resume"), () => apiBlob("/api/workspace/resume/pdf")]) {
      await expect(send()).rejects.toMatchObject({ name: "ApiError", status: 500, data: {} });
    }
  });

  it("preserves successful array responses", async () => {
    const { api } = await freshApi();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse(["a", "b"], 200)));
    await expect(api<string[]>("/api/list")).resolves.toEqual(["a", "b"]);
  });

  it("uses the same validation-detail decoder for JSON and binary requests", async () => {
    const { api, apiBlob, ApiError } = await freshApi();
    const detail = [{ msg: "Required field missing" }, { msg: "Invalid URL" }];
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => jsonResponse({ detail }, 422)));
    for (const send of [() => api("/api/workspace/resume"), () => apiBlob("/api/workspace/resume/pdf")]) {
      await expect(send()).rejects.toMatchObject({
        name: "ApiError", status: 422,
        message: "Required field missing; Invalid URL",
        data: { detail },
      } satisfies Partial<InstanceType<typeof ApiError>>);
    }
  });

  it("serializes JSON when browser form globals are unavailable", async () => {
    const { api } = await freshApi();
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }, 200));
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("FormData", undefined);
    vi.stubGlobal("Blob", undefined);
    await api("/api/workspace/resume", { method: "POST", body: { version: 1 } });
    expect((fetchMock.mock.calls[0]![1] as RequestInit).body).toBe('{"version":1}');
  });

  it("shares request serialization and auth for JSON and binary POSTs", async () => {
    const { api, apiBlob } = await freshApi();
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ ok: true }, 200))
      .mockResolvedValueOnce(new Response(new Blob(["pdf"]), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await api("/api/workspace/resume", { method: "POST", body: { version: 1 } });
    await apiBlob("/api/workspace/resume/pdf", { method: "POST", body: { version: 1 } });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const json = fetchMock.mock.calls[0]![1] as RequestInit;
    const binary = fetchMock.mock.calls[1]![1] as RequestInit;
    expect(json.body).toBe('{"version":1}');
    expect(binary.body).toBe(json.body);
    expect(new Headers(binary.headers).get("Content-Type")).toBe("application/json");
  });
});
