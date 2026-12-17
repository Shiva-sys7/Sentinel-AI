import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BrowserRouter } from "react-router";
import { beforeEach, expect, test, vi } from "vitest";
import type { Incident, IncidentDetail, Me } from "../api";
import { App } from "../App";
import { FakeEventSource } from "./setup";

const me = (role: Me["user"]["role"]): Me => ({
  user: { id: "u1", name: "Asha", email: "a@x.dev", role },
  tenant_name: "Acme",
  demo_mode: false,
});
const at = "2026-01-01T10:00:00Z";
const incident: Incident = {
  id: "i1",
  number: 7,
  title: "Connection pool exhausted",
  service: "payments-db",
  services: ["payments-db", "payments"],
  severity: "critical",
  status: "open",
  assignee: null,
  version: 1,
  alert_count: 42,
  first_alert_at: at,
  last_alert_at: at,
  opened_at: at,
  acknowledged_at: null,
  resolved_at: null,
};
const detail: IncidentDetail = {
  incident,
  analysis: {
    id: "an1",
    provider: "local",
    model: "rules-v1",
    fallback_reason: "Daily token budget reached",
    summary: "The payments database is out of connections.",
    root_cause: "Too many idle sessions.",
    root_service: "payments-db",
    confidence: 0.6,
    steps: ["End idle sessions"],
    citations: [{ runbook_id: "r1", title: "Pool runbook", section: "Mitigation" }],
    alerts_seen: 42,
    latency_ms: 3,
    feedback: null,
    created_at: at,
  },
  analysis_pending: false,
  timeline: [],
  spread: {
    start: at,
    end: "2026-01-01T10:10:00Z",
    lanes: [
      {
        service: "payments-db",
        depends_on: [],
        first_at: at,
        total: 40,
        worst: "critical",
        buckets: [40, 0],
      },
      {
        service: "payments",
        depends_on: ["payments-db"],
        first_at: at,
        total: 2,
        worst: "high",
        buckets: [0, 2],
      },
    ],
  },
};

type Handler = (body: unknown, url: URL) => [number, unknown];
let routes: Record<string, Handler>;
let calls: string[];

beforeEach(() => {
  calls = [];
  routes = {
    "GET /v1/auth/me": () => [200, me("responder")],
    "GET /v1/incidents": () => [200, { items: [incident], next_cursor: null }],
    "GET /v1/incidents/i1": () => [200, detail],
    "GET /v1/users": () => [200, [me("responder").user]],
  };
  vi.stubGlobal("fetch", (path: string, init: RequestInit) => {
    const url = new URL(path, "http://x");
    const key = `${init.method ?? "GET"} ${url.pathname}`;
    calls.push(key + url.search);
    const body: unknown = typeof init.body === "string" ? JSON.parse(init.body) : undefined;
    const [status, data] = routes[key]?.(body, url) ?? [404, { detail: `No mock for ${key}` }];
    return Promise.resolve(new Response(status === 204 ? null : JSON.stringify(data), { status }));
  });
});

function open(path: string) {
  history.replaceState(null, "", path);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

test("signs in, and explains a wrong password", async () => {
  routes["GET /v1/auth/me"] = () => [401, { detail: "Sign in to continue" }];
  routes["POST /v1/auth/login"] = (body) =>
    (body as { password: string }).password === "right"
      ? [200, me("responder")]
      : [401, { detail: "Email or password is incorrect" }];
  const user = open("/");
  await user.type(await screen.findByLabelText("Email"), "a@x.dev");
  await user.type(screen.getByLabelText("Password"), "wrong");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Email or password is incorrect");
  await user.clear(screen.getByLabelText("Password"));
  await user.type(screen.getByLabelText("Password"), "right");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByText("Connection pool exhausted")).toBeVisible();
});

test("shows the analysis, its source, and that no model wrote it", async () => {
  open("/incidents/i1");
  const panel = await screen.findByRole("region", { name: "Likely cause" });
  expect(within(panel).getByText("End idle sessions")).toBeVisible();
  expect(within(panel).getByRole("link", { name: "Pool runbook" })).toHaveAttribute(
    "href",
    "/runbooks/r1",
  );
  expect(panel).toHaveTextContent("Written by built-in rules, not an AI model.");
  expect(panel).toHaveTextContent("Daily token budget reached");
});

test("acknowledging sends the version that was read", async () => {
  const sent = vi.fn();
  routes["PATCH /v1/incidents/i1"] = (body) => {
    sent(body);
    const updated = { ...incident, status: "acknowledged" as const, version: 2 };
    routes["GET /v1/incidents/i1"] = () => [200, { ...detail, incident: updated }];
    return [200, updated];
  };
  const user = open("/incidents/i1");
  await user.click(await screen.findByRole("button", { name: "Acknowledge" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Acknowledge" })).toBeNull());
  expect(sent).toHaveBeenCalledExactlyOnceWith({ status: "acknowledged", version: 1 });
});

test("a conflicting edit explains itself and reloads the newer version", async () => {
  routes["PATCH /v1/incidents/i1"] = () => {
    const newer = { ...incident, status: "resolved" as const, version: 2, resolved_at: at };
    routes["GET /v1/incidents/i1"] = () => [200, { ...detail, incident: newer }];
    return [409, { detail: "Someone else just updated this incident." }];
  };
  const user = open("/incidents/i1");
  await user.click(await screen.findByRole("button", { name: "Acknowledge" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Someone else");
  expect(await screen.findByRole("button", { name: "Reopen" })).toBeVisible();
});

test("viewers get no controls that the server would refuse", async () => {
  routes["GET /v1/auth/me"] = () => [200, me("viewer")];
  open("/incidents/i1");
  await screen.findByRole("heading", { level: 1 });
  for (const name of ["Acknowledge", "Resolve", "Add note", "Analyse again"]) {
    expect(screen.queryByRole("button", { name })).toBeNull();
  }
});

test("filters go to the server and into the URL", async () => {
  const user = open("/incidents");
  await screen.findByText("Connection pool exhausted");
  await user.click(screen.getByRole("button", { name: "Critical" }));
  await user.type(screen.getByRole("searchbox"), "pool");
  await waitFor(() =>
    expect(calls).toContain(
      "GET /v1/incidents?status=open&status=acknowledged&severity=critical&q=pool",
    ),
  );
  expect(location.search).toBe("?severity=critical&q=pool");
  // Debounced: typing four letters must not send four searches.
  expect(calls.filter((c) => c.includes("q=po")).length).toBeLessThanOrEqual(2);
});

test("a burst of live events becomes one refetch", async () => {
  open("/incidents/i1");
  await screen.findByRole("heading", { level: 1 });
  const before = calls.filter((c) => c === "GET /v1/incidents/i1").length;
  act(() => {
    for (let i = 0; i < 50; i++)
      FakeEventSource.last?.emit({ type: "incident", incident_id: "i1" });
  });
  await waitFor(() =>
    expect(calls.filter((c) => c === "GET /v1/incidents/i1").length).toBe(before + 1),
  );
  await new Promise((r) => setTimeout(r, 600));
  expect(calls.filter((c) => c === "GET /v1/incidents/i1").length).toBe(before + 1);
});

test("says when live updates stop", async () => {
  open("/incidents");
  await screen.findByText("Connection pool exhausted");
  act(() => FakeEventSource.last?.onerror?.());
  expect(screen.getByText(/Live updates are paused/)).toBeVisible();
  act(() => FakeEventSource.last?.onopen?.());
  expect(screen.queryByText(/Live updates are paused/)).toBeNull();
});

test("the chart has an equivalent table", async () => {
  const user = open("/incidents/i1");
  await user.click(await screen.findByRole("button", { name: "Show as table" }));
  expect(screen.getByRole("cell", { name: "40" })).toBeVisible();
});
