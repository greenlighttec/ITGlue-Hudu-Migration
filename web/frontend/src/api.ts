// The only place that knows where the API is and how to authenticate.
const BASE = (import.meta.env.VITE_API_URL ?? "") + "/api/v1";

export type Json = Record<string, any>;
export interface Page<T = Json> { items: T[]; total: number; limit: number; offset: number }

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) { super(message); }
}

let token: string | null = null;
let askCode: (() => Promise<boolean>) | null = null;
let onSignedOut: () => void = () => {};

export const session = {
  set(reply: Json) { token = reply.access_token; },
  clear() { token = null; },
  onCodeNeeded(handler: () => Promise<boolean>) { askCode = handler; },
  onSignedOut(handler: () => void) { onSignedOut = handler; },
};

async function send(method: string, path: string, body?: unknown): Promise<Response> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    return await fetch(BASE + path, { method, headers, credentials: "include", body: method === "GET" || method === "DELETE" ? undefined : JSON.stringify(body ?? {}) });
  } catch {
    throw new ApiError(0, "The server cannot be reached");
  }
}

// Refresh tokens work once, so tabs take turns.
export async function refresh(): Promise<Json | null> {
  const run = async () => {
    const reply = await send("POST", "/auth/refresh");
    if (!reply.ok) return null;
    const data = await reply.json();
    session.set(data);
    return data;
  };
  return navigator.locks ? navigator.locks.request("hudutools-refresh", run) : run();
}
let refreshing: Promise<Json | null> | null = null;

function message(detail: any): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => `${(d.loc ?? []).slice(1).join(" ")}: ${d.msg}`).join("; ");
  return detail?.message ?? "Something went wrong";
}

async function call(method: string, path: string, body?: unknown, retry = true): Promise<Response> {
  const reply = await send(method, path, body);
  if (reply.ok) return reply;
  const detail = (await reply.json().catch(() => ({})))?.detail;
  if (reply.status === 401 && retry && token) {
    refreshing ??= refresh().finally(() => { refreshing = null; });
    if (await refreshing) return call(method, path, body, false);
    session.clear();
    onSignedOut();
  }
  if (reply.status === 403 && retry && askCode && ["mfa_required", "step_up_required"].includes(detail?.code) && (await askCode())) return call(method, path, body, false);
  throw new ApiError(reply.status, message(detail), detail?.code);
}

async function data(reply: Promise<Response>): Promise<any> {
  const r = await reply;
  return r.status === 204 ? null : r.json();
}

export const api = {
  get: (path: string, query: Json = {}) => {
    const q = new URLSearchParams(Object.entries(query).filter(([, v]) => v !== "" && v !== undefined && v !== null).map(([k, v]) => [k, String(v)]));
    return data(call("GET", path + (q.size ? `?${q}` : "")));
  },
  post: (path: string, body?: unknown) => data(call("POST", path, body)),
  put: (path: string, body?: unknown) => data(call("PUT", path, body)),
  patch: (path: string, body?: unknown) => data(call("PATCH", path, body)),
  del: (path: string) => data(call("DELETE", path)),
  async download(path: string, name: string) {
    const url = URL.createObjectURL(await (await call("GET", path)).blob());
    Object.assign(document.createElement("a"), { href: url, download: name }).click();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  },
};
