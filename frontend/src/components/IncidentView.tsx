import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, ApiError, type IncidentDetail, type IncidentPatch } from "../api";
import { dateTime, duration, number, plural, time } from "../format";
import { useCanRespond, useNow, useUsers } from "../hooks";
import { AnalysisPanel } from "./AnalysisPanel";
import { SpreadChart } from "./SpreadChart";
import { ErrorNote, SeverityTag, StatusTag } from "./ui";

export function IncidentView({ id }: { id: string }) {
  const query = useQuery({
    queryKey: ["incident", id],
    queryFn: ({ signal }) => api.incident(id, signal),
  });
  if (query.data) return <Detail data={query.data} />;
  if (query.error) return <ErrorNote error={query.error} retry={() => void query.refetch()} />;
  return <p className="pad">Loading incident</p>;
}

function Detail({ data }: { data: IncidentDetail }) {
  const { incident, analysis, spread, timeline } = data;
  const now = useNow();
  const end = incident.resolved_at ? Date.parse(incident.resolved_at) : now;
  return (
    <article className="detail">
      <Link className="back" to="/incidents">
        All incidents
      </Link>
      <header>
        <p className="detail-meta">
          <SeverityTag value={incident.severity} />
          <StatusTag value={incident.status} />
          <span>#{incident.number}</span>
        </p>
        <h1>{incident.title}</h1>
        <p>
          {plural(incident.alert_count, "alert")} from {plural(incident.services.length, "service")}
          . Opened {dateTime(incident.opened_at)}
          {incident.resolved_at ? ", resolved after " : ", running for "}
          {duration(Math.max(0, (end - Date.parse(incident.opened_at)) / 1000))}.
        </p>
        <Actions key={incident.id} data={data} />
      </header>
      <SpreadChart spread={spread} root={analysis?.root_service ?? null} />
      <AnalysisPanel
        key={`analysis-${incident.id}`}
        incidentId={incident.id}
        analysis={analysis}
        pending={data.analysis_pending}
      />
      <Timeline key={`timeline-${incident.id}`} id={incident.id} entries={timeline} />
      <Alerts key={`alerts-${incident.id}`} id={incident.id} total={incident.alert_count} />
    </article>
  );
}

function Actions({ data: { incident } }: { data: IncidentDetail }) {
  const client = useQueryClient();
  const canRespond = useCanRespond();
  const users = useUsers();
  const update = useMutation({
    mutationFn: (patch: Omit<IncidentPatch, "version">) =>
      api.updateIncident(incident.id, { ...patch, version: incident.version }),
    onSuccess: (updated) => {
      client.setQueryData<IncidentDetail>(["incident", incident.id], (old) =>
        old ? { ...old, incident: updated } : old,
      );
      void client.invalidateQueries({ queryKey: ["incidents"] });
      void client.invalidateQueries({ queryKey: ["incident", incident.id] });
    },
    onError: (error) => {
      // Someone else changed it first: load their version so the next try starts from it.
      if (error instanceof ApiError && error.status === 409) {
        void client.invalidateQueries({ queryKey: ["incident", incident.id] });
      }
    },
  });

  if (!canRespond) {
    return <p>Assigned to {incident.assignee?.name ?? "nobody"}.</p>;
  }
  return (
    <>
      <div className="actions">
        {incident.status === "open" && (
          <button
            className="primary"
            disabled={update.isPending}
            onClick={() => update.mutate({ status: "acknowledged" })}
          >
            Acknowledge
          </button>
        )}
        {incident.status !== "resolved" ? (
          <button
            className={incident.status === "acknowledged" ? "primary" : ""}
            disabled={update.isPending}
            onClick={() => update.mutate({ status: "resolved" })}
          >
            Resolve
          </button>
        ) : (
          <button disabled={update.isPending} onClick={() => update.mutate({ status: "open" })}>
            Reopen
          </button>
        )}
        <label>
          Assigned to
          <select
            value={incident.assignee?.id ?? ""}
            disabled={update.isPending || !users.data}
            onChange={(e) => update.mutate({ assignee_id: e.target.value || null })}
          >
            <option value="">Nobody</option>
            {users.data?.map((u) => (
              <option key={u.id} value={u.id}>
                {u.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      {update.error && <ErrorNote error={update.error} />}
    </>
  );
}

function Timeline({ id, entries }: { id: string; entries: IncidentDetail["timeline"] }) {
  const client = useQueryClient();
  const canRespond = useCanRespond();
  const [text, setText] = useState("");
  const add = useMutation({
    mutationFn: () => api.addNote(id, text.trim()),
    onSuccess: () => {
      setText("");
      return client.invalidateQueries({ queryKey: ["incident", id] });
    },
  });
  return (
    <section aria-labelledby="timeline-title">
      <h2 id="timeline-title">Timeline</h2>
      {canRespond && (
        <form
          className="note"
          onSubmit={(e) => {
            e.preventDefault();
            if (text.trim()) add.mutate();
          }}
        >
          <label htmlFor="note">Add a note</label>
          <textarea
            id="note"
            rows={2}
            maxLength={4000}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <button disabled={add.isPending || !text.trim()}>Add note</button>
          {add.error && <ErrorNote error={add.error} />}
        </form>
      )}
      <ol className="timeline">
        {entries.map((e) => (
          <li key={e.id} className={e.kind === "note" ? "is-note" : ""}>
            <time dateTime={e.created_at} title={dateTime(e.created_at)}>
              {time(e.created_at)}
            </time>
            <div>
              {e.actor_name && <strong>{e.actor_name}</strong>}
              <p>{e.message}</p>
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Alerts({ id, total }: { id: string; total: number }) {
  const [open, setOpen] = useState(false);
  const query = useInfiniteQuery({
    queryKey: ["incident", id, "alerts"],
    queryFn: ({ pageParam }) => api.incidentAlerts(id, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: open,
  });
  const rows = query.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section aria-labelledby="alerts-title">
      <div className="section-head">
        <h2 id="alerts-title">Alerts</h2>
        <button className="quiet" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide alerts" : `Show ${number(total)}`}
        </button>
      </div>
      {open && query.error && <ErrorNote error={query.error} />}
      {open && rows.length > 0 && (
        <div className="scroll-x">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Severity</th>
                <th>Service</th>
                <th>Alert</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((a) => (
                <tr key={a.id}>
                  <td className="nowrap">{time(a.occurred_at)}</td>
                  <td>
                    <SeverityTag value={a.severity} />
                  </td>
                  <td className="nowrap">{a.service}</td>
                  <td>
                    {a.title}
                    <div className="hint">{a.description}</div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {query.hasNextPage && (
            <button disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
              Show more
            </button>
          )}
        </div>
      )}
    </section>
  );
}
