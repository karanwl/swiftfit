import type { paths } from "./api-schema";

export class ApiError extends Error {
  readonly status: number;
  readonly data: Record<string, unknown>;

  constructor(message: string, status: number, data: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

export class ApiNotConfiguredError extends Error {
  constructor() {
    super("The SwiftFit server is not reachable.");
    this.name = "ApiNotConfiguredError";
  }
}

// SAME ORIGIN. The SwiftFit server serves this app and its API from one
// address, so every call is a plain relative path ("/api/..."). In
// development `next dev` forwards /api to the server (see next.config.ts).
export function apiBase(_path: string = ""): string {
  return "";
}

export function publicUrl(path: string): string {
  return path;
}

function jsonHeaders(extra: HeadersInit | undefined, body: BodyInit | null | undefined): HeadersInit {
  const headers = new Headers(extra);
  const isFormData = typeof FormData !== "undefined" && body instanceof FormData;
  if (body != null && !isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return headers;
}

export interface ApiOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
}

function requestBody(body: unknown): BodyInit | undefined {
  if (body === undefined || body === null) return undefined;
  if (typeof body === "string" ||
      (typeof FormData !== "undefined" && body instanceof FormData) ||
      (typeof Blob !== "undefined" && body instanceof Blob)) {
    return body as BodyInit;
  }
  return JSON.stringify(body);
}

async function request(path: string, options: ApiOptions): Promise<Response> {
  const { body, headers, ...rest } = options;
  const payload = requestBody(body);
  try {
    return await fetch(apiBase(path) + path, {
      ...rest,
      body: payload,
      credentials: "same-origin",
      headers: jsonHeaders(headers, payload),
    });
  } catch {
    throw new Error("Can't reach the SwiftFit server. Is it still running?");
  }
}

function asRecord(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function errorDetail(data: Record<string, unknown>): string {
  const detail = data.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const message = (detail as { message?: unknown }).message;
    return typeof message === "string" ? message : "";
  }
  if (Array.isArray(detail)) {
    return detail.map((item) => typeof item?.msg === "string" ? item.msg : "").filter(Boolean).join("; ");
  }
  return "";
}

function responseError(response: Response, data: Record<string, unknown>): ApiError {
  return new ApiError(
    errorDetail(data) || response.statusText || `Request failed (${response.status})`,
    response.status,
    data,
  );
}

export async function apiBlob(path: string, options: ApiOptions = {}): Promise<Blob> {
  // Binary endpoints can also be POSTs (the anonymous editor submits its draft).
  const response = await request(path, options);
  if (!response.ok) {
    let data: Record<string, unknown> = {};
    try {
      data = asRecord(await response.json());
    } catch {
      // A non-JSON error must still retain its HTTP status.
    }
    throw responseError(response, data);
  }
  return response.blob();
}

export async function api<T = unknown>(path: string, options: ApiOptions = {}): Promise<T> {
  const response = await request(path, options);
  const text = await response.text();
  let data: unknown;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(
      response.ok
        ? "Unexpected response from server."
        : response.statusText || `Request failed (${response.status})`,
    );
  }

  if (!response.ok) throw responseError(response, asRecord(data));
  return data as T;
}

type JsonOf<T> = T extends { content: { "application/json": infer B } } ? B : never;

export type Get<P extends keyof paths> = paths[P] extends {
  get: { responses: { 200: infer R } };
}
  ? JsonOf<R>
  : never;

export type Post<P extends keyof paths> = paths[P] extends {
  post: { responses: { 200: infer R } };
}
  ? JsonOf<R>
  : never;

export const get = <P extends keyof paths & string>(path: P, init?: ApiOptions) =>
  api<Get<P>>(path, { ...init, method: "GET" });

export const post = <P extends keyof paths & string>(path: P, body?: unknown, init?: ApiOptions) =>
  api<Post<P>>(path, { ...init, method: "POST", body });
