/**
 * Typed API client.
 *
 * One place that knows about auth headers, the error envelope, and the base URL.
 * Errors are re-thrown as `ApiRequestError` carrying the backend's `code`, so UI can
 * branch on a stable identifier rather than parsing message text.
 */

import type {
  DealerDetail,
  DealerSummary,
  ReportDetail,
  ReportSummary,
  ReviewStatus,
  RunSummary,
  TokenResponse,
  UserSummary,
} from "./types";

/**
 * The API is a separate Vercel deployment, so its origin is supplied at build time.
 * The localhost fallback only applies to `next dev`; a production build without
 * `NEXT_PUBLIC_API_BASE_URL` would otherwise ship pointing at the developer's machine,
 * which fails silently in the browser rather than at build time.
 */
const BASE_URL = (
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1"
).replace(/\/$/, "");

if (
  process.env.NODE_ENV === "production" &&
  !process.env.NEXT_PUBLIC_API_BASE_URL
) {
  throw new Error(
    "NEXT_PUBLIC_API_BASE_URL is not set. Point it at the API deployment, " +
      "e.g. https://ate-api.vercel.app/api/v1",
  );
}

const TOKEN_KEY = "ate.access_token";
const REFRESH_KEY = "ate.refresh_token";

export class ApiRequestError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly status: number,
    readonly details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiRequestError";
  }
}

/* --- token storage ------------------------------------------------------ */

export const tokens = {
  get access(): string | null {
    if (typeof window === "undefined") return null;
    return window.localStorage.getItem(TOKEN_KEY);
  },
  get refresh(): string | null {
    if (typeof window === "undefined") return null;
    return window.localStorage.getItem(REFRESH_KEY);
  },
  set(access: string, refresh: string) {
    window.localStorage.setItem(TOKEN_KEY, access);
    window.localStorage.setItem(REFRESH_KEY, refresh);
  },
  clear() {
    window.localStorage.removeItem(TOKEN_KEY);
    window.localStorage.removeItem(REFRESH_KEY);
  },
};

/* --- core request ------------------------------------------------------- */

async function request<T>(
  path: string,
  init: RequestInit = {},
  retryOnUnauthorized = true,
): Promise<T> {
  const headers = new Headers(init.headers);
  if (!(init.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  const access = tokens.access;
  if (access) headers.set("Authorization", `Bearer ${access}`);

  const response = await fetch(`${BASE_URL}${path}`, { ...init, headers });

  // A single transparent refresh attempt: an access token expiring mid-review should
  // not throw a reviewer back to the login screen with unsaved context.
  if (response.status === 401 && retryOnUnauthorized && tokens.refresh) {
    const refreshed = await tryRefresh();
    if (refreshed) return request<T>(path, init, false);
  }

  if (!response.ok) {
    let code = "request_failed";
    let message = `Request failed with status ${response.status}`;
    let details: Record<string, unknown> = {};
    try {
      const body = await response.json();
      if (body?.error) {
        code = body.error.code ?? code;
        message = body.error.message ?? message;
        details = body.error.details ?? {};
      }
    } catch {
      /* non-JSON error body; keep the defaults */
    }
    throw new ApiRequestError(code, message, response.status, details);
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

async function tryRefresh(): Promise<boolean> {
  try {
    const response = await fetch(`${BASE_URL}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: tokens.refresh }),
    });
    if (!response.ok) return false;
    const data = (await response.json()) as TokenResponse;
    tokens.set(data.access_token, data.refresh_token);
    return true;
  } catch {
    return false;
  }
}

/* --- endpoints ---------------------------------------------------------- */

export const api = {
  async login(email: string, password: string): Promise<TokenResponse> {
    const data = await request<TokenResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    tokens.set(data.access_token, data.refresh_token);
    return data;
  },

  logout() {
    tokens.clear();
  },

  me: () => request<UserSummary>("/auth/me"),

  listDealers: () => request<DealerSummary[]>("/clients"),

  getDealer: (slug: string) => request<DealerDetail>(`/clients/${slug}`),

  verifyText: (payload: {
    dealer_slug: string;
    content: string;
    content_type: string;
    source_format?: string | null;
    title?: string | null;
  }) =>
    request<RunSummary>("/verification/text", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  verifyUpload: (dealerSlug: string, contentType: string, file: File) => {
    const form = new FormData();
    form.append("dealer_slug", dealerSlug);
    form.append("content_type", contentType);
    form.append("file", file);
    return request<RunSummary>("/verification/upload", {
      method: "POST",
      body: form,
    });
  },

  verifyUrl: (payload: {
    dealer_slug: string;
    url: string;
    content_type: string;
    render_javascript: boolean;
  }) =>
    request<RunSummary>("/verification/url", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getRun: (id: string) => request<RunSummary>(`/verification/runs/${id}`),

  listRuns: (dealerSlug?: string) =>
    request<RunSummary[]>(
      `/verification/runs${dealerSlug ? `?dealer_slug=${encodeURIComponent(dealerSlug)}` : ""}`,
    ),

  listReports: (params: { dealer_slug?: string; q?: string; review_status?: ReviewStatus } = {}) => {
    const search = new URLSearchParams();
    if (params.dealer_slug) search.set("dealer_slug", params.dealer_slug);
    if (params.q) search.set("q", params.q);
    if (params.review_status) search.set("review_status", params.review_status);
    const query = search.toString();
    return request<ReportSummary[]>(`/reports${query ? `?${query}` : ""}`);
  },

  getReport: (id: string) => request<ReportDetail>(`/reports/${id}`),

  reportHistory: (id: string) => request<ReportSummary[]>(`/reports/${id}/history`),

  approvals: (id: string) =>
    request<Array<Record<string, string>>>(`/reports/${id}/approvals`),

  transitionReview: (id: string, to_status: ReviewStatus, comment = "") =>
    request<ReportSummary>(`/reports/${id}/review`, {
      method: "POST",
      body: JSON.stringify({ to_status, comment }),
    }),

  /** Exports return a binary body, so this bypasses the JSON path deliberately. */
  async exportReport(
    id: string,
    format: "PDF" | "XLSX" | "CSV" | "JSON",
  ): Promise<{ blob: Blob; filename: string }> {
    const response = await fetch(`${BASE_URL}/reports/${id}/export`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${tokens.access ?? ""}`,
      },
      body: JSON.stringify({ format }),
    });
    if (!response.ok) {
      throw new ApiRequestError("export_failed", "Export failed.", response.status);
    }
    const disposition = response.headers.get("content-disposition") ?? "";
    const match = disposition.match(/filename="?([^";]+)"?/);
    return {
      blob: await response.blob(),
      filename: match?.[1] ?? `ate-report-${id}.${format.toLowerCase()}`,
    };
  },

  health: () => request<Record<string, unknown>>("/admin/health"),

  knowledgeIssues: () =>
    request<Array<{ path: string; message: string; fatal: boolean }>>(
      "/admin/knowledge/issues",
    ),

  reindex: () => request<Record<string, unknown>>("/admin/knowledge/reindex", { method: "POST" }),
};

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}
