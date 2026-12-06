// Shared fetch wrapper. Exports: apiGet, apiPost, apiDelete, ApiError.
// Sends cookies, adds Django's X-CSRFToken on unsafe methods (fetching the cookie
// from GET /api/auth/csrf on first use), and throws ApiError on non-2xx.
const BASE = import.meta.env.VITE_API_BASE_URL ?? "";

export class ApiError extends Error {
  constructor(public status: number, public data: any) {
    super(data?.detail ?? `Request failed: ${status}`);
  }
  /** Field errors as { field: [msgs] } ("__all__" = non-field), from {"errors": {...}} bodies. */
  get fieldErrors(): Record<string, string[]> {
    return this.data?.errors ?? {};
  }
}

const cookie = (name: string) =>
  document.cookie.split("; ").find((r) => r.startsWith(`${name}=`))?.slice(name.length + 1);

// Used when the cookie is unreadable (cross-origin API); same-origin reads the cookie.
let csrfToken = "";

async function request<T>(method: string, path: string, body?: unknown, retried = false): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    if (!cookie("csrftoken") && !csrfToken) {
      const r = await fetch(`${BASE}/api/auth/csrf`, { credentials: "include" });
      csrfToken = (await r.json().catch(() => ({})))?.csrfToken ?? "";
    }
    headers["X-CSRFToken"] = decodeURIComponent(cookie("csrftoken") ?? "") || csrfToken;
  }
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers,
    credentials: "include",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  // Django rotates the CSRF token on login/logout, which makes a cached cross-origin token stale.
  // A CSRF rejection is an HTML 403 (no JSON body): fetch a fresh token and retry once.
  if (res.status === 403 && method !== "GET" && !retried && !(await res.clone().json().catch(() => undefined))) {
    csrfToken = "";
    return request<T>(method, path, body, true);
  }
  const data = res.status === 204 ? undefined : await res.json().catch(() => undefined);
  if (!res.ok) throw new ApiError(res.status, data);
  return data as T;
}

export const apiGet = <T>(path: string) => request<T>("GET", path);
export const apiPost = <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
export const apiDelete = <T = void>(path: string) => request<T>("DELETE", path);
