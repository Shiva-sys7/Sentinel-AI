import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { api, type Incident, type IncidentFilters, type Severity, type Status } from "../api";
import { IncidentView } from "../components/IncidentView";
import { Empty, ErrorNote, SeverityTag, StatusTag } from "../components/ui";
import { ago, plural } from "../format";
import { useCanRespond, useDebounced, useMe, useNow } from "../hooks";

const VIEWS: Record<string, { label: string; status: Status[] }> = {
  active: { label: "Active", status: ["open", "acknowledged"] },
  resolved: { label: "Resolved", status: ["resolved"] },
  all: { label: "All", status: [] },
};
const SEVERITIES: Severity[] = ["critical", "high", "medium", "low"];

/** Filters live in the URL, so a filtered view can be shared and Back works. */
function useFilters() {
  const [params, setParams] = useSearchParams();
  const requested = params.get("view") ?? "active";
  const view = requested in VIEWS ? requested : "active";
  const severity = SEVERITIES.filter((s) => params.getAll("severity").includes(s));
  const q = params.get("q") ?? "";
  const set = (key: string, values: string[]) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        next.delete(key);
        values.filter(Boolean).forEach((v) => next.append(key, v));
        return next;
      },
      { replace: true },
    );
  return { view, severity, q, set };
}

export function IncidentsPage() {
  const { id } = useParams();
  const { view, severity, q, set } = useFilters();
  const [search, setSearch] = useState(q);
  const settled = useDebounced(search, 250);
  const now = useNow();
  const [params] = useSearchParams();
  const navigate = useNavigate();

  useEffect(() => {
    if (settled !== q) set("q", [settled]);
    // Only a settled change of the text box should write to the URL.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settled]);

  const filters: IncidentFilters = { status: VIEWS[view]?.status ?? [], severity, q };
  const list = useInfiniteQuery({
    queryKey: ["incidents", filters],
    queryFn: ({ pageParam, signal }) => api.incidents(filters, pageParam, signal),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: (old) => old, // keep the old list on screen while a new filter loads
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const link = (i: Incident) => ({ pathname: `/incidents/${i.id}`, search: params.toString() });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement).closest("input, textarea, select");
      if (typing || e.metaKey || e.ctrlKey || e.altKey || !["j", "k"].includes(e.key)) return;
      const step = e.key === "j" ? 1 : -1;
      const next = items[items.findIndex((i) => i.id === id) + step] ?? null;
      if (next) void navigate(link(next), { replace: true });
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  return (
    <div className={`triage${id ? " has-selection" : ""}`}>
      <section className="queue" aria-label="Incident list">
        <div className="queue-head">
          <div className="tabs" role="group" aria-label="Show incidents">
            {Object.entries(VIEWS).map(([key, v]) => (
              <button key={key} aria-pressed={view === key} onClick={() => set("view", [key])}>
                {v.label}
              </button>
            ))}
          </div>
          <input
            type="search"
            aria-label="Search incidents"
            placeholder="Title, service or number"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <div className="chips" role="group" aria-label="Filter by severity">
            {SEVERITIES.map((s) => (
              <button
                key={s}
                aria-pressed={severity.includes(s)}
                onClick={() =>
                  set(
                    "severity",
                    severity.includes(s) ? severity.filter((x) => x !== s) : [...severity, s],
                  )
                }
              >
                <SeverityTag value={s} />
              </button>
            ))}
          </div>
        </div>
        {list.error && <ErrorNote error={list.error} retry={() => void list.refetch()} />}
        {list.isPending && <p className="pad">Loading incidents</p>}
        {list.isSuccess && items.length === 0 && (
          <Empty title={q || severity.length ? "No incidents match" : "Nothing needs attention"}>
            <p>
              {q || severity.length
                ? "Clear a filter to see more."
                : "New incidents appear here by themselves."}
            </p>
          </Empty>
        )}
        <ul className="incident-list">
          {items.map((i) => (
            <li key={i.id}>
              <Link to={link(i)} aria-current={i.id === id ? "page" : undefined}>
                <span className="row-top">
                  <SeverityTag value={i.severity} />
                  <span className="hint">{ago(i.last_alert_at, now)}</span>
                </span>
                <strong>{i.title}</strong>
                <span className="row-bottom">
                  <span>
                    {i.service}
                    {i.services.length > 1 && ` and ${i.services.length - 1} more`}
                  </span>
                  <span>{plural(i.alert_count, "alert")}</span>
                </span>
                {i.status !== "open" && (
                  <span className="row-bottom">
                    <StatusTag value={i.status} />
                    <span>{i.assignee?.name}</span>
                  </span>
                )}
              </Link>
            </li>
          ))}
        </ul>
        {list.hasNextPage && (
          <button
            className="more"
            disabled={list.isFetchingNextPage}
            onClick={() => void list.fetchNextPage()}
          >
            Show older incidents
          </button>
        )}
        <Simulate />
      </section>
      <section className="pane" aria-label="Selected incident">
        {id ? (
          <IncidentView id={id} />
        ) : (
          <Empty title="Pick an incident">
            <p>
              Press <kbd>J</kbd> and <kbd>K</kbd> to move through the list.
            </p>
          </Empty>
        )}
      </section>
    </div>
  );
}

function Simulate() {
  const { demo_mode } = useMe();
  const canRespond = useCanRespond();
  const run = useMutation({ mutationFn: api.simulate });
  if (!demo_mode || !canRespond) return null;
  return (
    <div className="simulate">
      <button disabled={run.isPending} onClick={() => run.mutate()}>
        Simulate an outage
      </button>
      <p className="hint" role="status">
        {run.data
          ? `Sent ${run.data.alerts} alerts for "${run.data.scenario}".`
          : "Sends made-up alerts through the real pipeline."}
      </p>
      {run.error && <ErrorNote error={run.error} />}
    </div>
  );
}
