import type { components } from "./api-types";

type Schemas = components["schemas"];
export type Me = Schemas["MeOut"];
export type User = Schemas["UserOut"];
export type Incident = Schemas["IncidentOut"];
export type IncidentPage = Schemas["IncidentPage"];
export type IncidentDetail = Schemas["IncidentDetail"];
export type IncidentPatch = Schemas["IncidentPatch"];
export type Analysis = Schemas["AnalysisOut"];
export type Spread = Schemas["Spread"];
export type AlertPage = Schemas["AlertPage"];
export type TimelineEntry = Schemas["TimelineOut"];
export type Runbook = Schemas["RunbookOut"];
export type RunbookInput = Schemas["RunbookIn"];
export type SearchHit = Schemas["SearchHit"];
export type ApiKey = Schemas["ApiKeyOut"];
export type NewApiKey = Schemas["ApiKeyCreated"];
export type Overview = Schemas["OverviewOut"];
export type Severity = Schemas["Severity"];
export type Status = Schemas["Status"];
export type Feedback = Schemas["FeedbackIn"]["feedback"];

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function describe(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const first = detail[0] as { loc?: (string | number)[]; msg?: string } | undefined;
    if (first?.msg) return `${first.loc?.at(-1) ?? "Input"}: ${first.msg}`;
  }
  return status >= 500
    ? "The server hit a problem. Try again in a moment."
    : "That request did not work.";
}

async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal) {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      signal: signal ?? null,
      credentials: "same-origin",
      headers: {
        "X-Requested-With": "sentinel",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "Cannot reach Sentinel. Check your connection.");
  }
  if (!response.ok) {
    const problem: unknown = await response.json().catch(() => null);
    throw new ApiError(response.status, describe(response.status, problem));
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export interface IncidentFilters {
  status: Status[];
  severity: Severity[];
  q: string;
}

export function incidentQuery(filters: IncidentFilters, cursor: number | null): string {
  const params = new URLSearchParams();
  filters.status.forEach((s) => params.append("status", s));
  filters.severity.forEach((s) => params.append("severity", s));
  if (filters.q) params.set("q", filters.q);
  if (cursor !== null) params.set("cursor", String(cursor));
  return params.toString();
}

export const api = {
  me: () => request<Me>("GET", "/v1/auth/me"),
  login: (email: string, password: string) =>
    request<Me>("POST", "/v1/auth/login", { email, password }),
  logout: () => request<undefined>("POST", "/v1/auth/logout"),

  incidents: (f: IncidentFilters, cursor: number | null, signal?: AbortSignal) =>
    request<IncidentPage>("GET", `/v1/incidents?${incidentQuery(f, cursor)}`, undefined, signal),
  incident: (id: string, signal?: AbortSignal) =>
    request<IncidentDetail>("GET", `/v1/incidents/${id}`, undefined, signal),
  incidentAlerts: (id: string, cursor: string | null) =>
    request<AlertPage>(
      "GET",
      `/v1/incidents/${id}/alerts${cursor ? `?${new URLSearchParams({ cursor }).toString()}` : ""}`,
    ),
  updateIncident: (id: string, patch: IncidentPatch) =>
    request<Incident>("PATCH", `/v1/incidents/${id}`, patch),
  addNote: (id: string, message: string) =>
    request<TimelineEntry>("POST", `/v1/incidents/${id}/notes`, { message }),
  analyze: (id: string) => request<{ queued: boolean }>("POST", `/v1/incidents/${id}/analyze`),
  rateAnalysis: (id: string, analysisId: string, feedback: Feedback) =>
    request<undefined>("PUT", `/v1/incidents/${id}/analyses/${analysisId}/feedback`, { feedback }),

  users: () => request<User[]>("GET", "/v1/users"),
  overview: (days: number) => request<Overview>("GET", `/v1/overview?days=${days}`),
  simulate: () => request<{ alerts: number; scenario: string }>("POST", "/v1/demo/simulate"),

  runbooks: () => request<Runbook[]>("GET", "/v1/runbooks"),
  searchRunbooks: (q: string, signal?: AbortSignal) =>
    request<SearchHit[]>(
      "GET",
      `/v1/runbooks/search?${new URLSearchParams({ q }).toString()}`,
      undefined,
      signal,
    ),
  createRunbook: (body: RunbookInput) => request<Runbook>("POST", "/v1/runbooks", body),
  updateRunbook: (id: string, body: RunbookInput) =>
    request<Runbook>("PUT", `/v1/runbooks/${id}`, body),
  deleteRunbook: (id: string) => request<undefined>("DELETE", `/v1/runbooks/${id}`),

  apiKeys: () => request<ApiKey[]>("GET", "/v1/api-keys"),
  createApiKey: (name: string) => request<NewApiKey>("POST", "/v1/api-keys", { name }),
  revokeApiKey: (id: string) => request<undefined>("DELETE", `/v1/api-keys/${id}`),
};
