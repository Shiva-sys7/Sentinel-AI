import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, type Runbook } from "../api";
import { Prose } from "../components/Prose";
import { Empty, ErrorNote } from "../components/ui";
import { dateTime } from "../format";
import { useCanRespond, useDebounced } from "../hooks";

export default function RunbooksPage() {
  const { id } = useParams();
  const canRespond = useCanRespond();
  const [text, setText] = useState("");
  const q = useDebounced(text.trim(), 250);
  const runbooks = useQuery({ queryKey: ["runbooks"], queryFn: api.runbooks });
  const hits = useQuery({
    queryKey: ["runbooks", "search", q],
    queryFn: ({ signal }) => api.searchRunbooks(q, signal),
    enabled: q.length >= 2,
    placeholderData: (old) => old,
  });
  const searching = q.length >= 2;
  const selected = runbooks.data?.find((r) => r.id === id);

  return (
    <div className={`triage${id ? " has-selection" : ""}`}>
      <section className="queue" aria-label="Runbook list">
        <div className="queue-head">
          <input
            type="search"
            aria-label="Search runbooks"
            placeholder="Describe the problem"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          {canRespond && (
            <Link className="button" to="/runbooks/new">
              New runbook
            </Link>
          )}
        </div>
        {runbooks.error && <ErrorNote error={runbooks.error} />}
        {hits.error && searching && <ErrorNote error={hits.error} />}
        {searching && hits.data?.length === 0 && (
          <Empty title="No runbook matches">
            <p>Try other words for the symptom or the service.</p>
          </Empty>
        )}
        {!searching && runbooks.data?.length === 0 && (
          <Empty title="No runbooks yet">
            <p>Write the first one, and analyses will start to cite it.</p>
          </Empty>
        )}
        <ul className="incident-list">
          {searching
            ? hits.data?.map((h, i) => (
                <li key={i}>
                  <Link
                    to={`/runbooks/${h.runbook_id}`}
                    aria-current={h.runbook_id === id ? "page" : undefined}
                  >
                    <strong>{h.title}</strong>
                    <span>
                      {h.section}: {h.content.slice(0, 110)}
                    </span>
                  </Link>
                </li>
              ))
            : runbooks.data?.map((r) => (
                <li key={r.id}>
                  <Link to={`/runbooks/${r.id}`} aria-current={r.id === id ? "page" : undefined}>
                    <strong>{r.title}</strong>
                    <span>{r.service ?? "Any service"}</span>
                  </Link>
                </li>
              ))}
        </ul>
      </section>
      <section className="pane" aria-label="Selected runbook">
        {id === "new" && canRespond && <Editor key="new" />}
        {selected && <RunbookView key={selected.id} runbook={selected} />}
        {!id && <Empty title="Pick a runbook" />}
        {id && id !== "new" && runbooks.isSuccess && !selected && (
          <Empty title="This runbook no longer exists" />
        )}
      </section>
    </div>
  );
}

function RunbookView({ runbook }: { runbook: Runbook }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const canRespond = useCanRespond();
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const remove = useMutation({
    mutationFn: () => api.deleteRunbook(runbook.id),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["runbooks"] });
      await navigate("/runbooks");
    },
  });
  if (editing) return <Editor runbook={runbook} done={() => setEditing(false)} />;
  return (
    <article className="detail">
      <Link className="back" to="/runbooks">
        All runbooks
      </Link>
      <header>
        <h1>{runbook.title}</h1>
        <p>
          {runbook.service ?? "Any service"}. Updated {dateTime(runbook.updated_at)}.
        </p>
        {canRespond && (
          <div className="actions">
            <button onClick={() => setEditing(true)}>Edit</button>
            {confirming ? (
              <>
                <button
                  className="danger"
                  disabled={remove.isPending}
                  onClick={() => remove.mutate()}
                >
                  Delete for good
                </button>
                <button className="quiet" onClick={() => setConfirming(false)}>
                  Keep it
                </button>
              </>
            ) : (
              <button className="quiet" onClick={() => setConfirming(true)}>
                Delete
              </button>
            )}
          </div>
        )}
        {remove.error && <ErrorNote error={remove.error} />}
      </header>
      <Prose text={runbook.body} />
    </article>
  );
}

const TEMPLATE = "When to use this.\n\n## Symptoms\n\n\n## Mitigation\n1. \n\n## Prevention\n";

function Editor({ runbook, done }: { runbook?: Runbook; done?: () => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [title, setTitle] = useState(runbook?.title ?? "");
  const [service, setService] = useState(runbook?.service ?? "");
  const [body, setBody] = useState(runbook?.body ?? TEMPLATE);
  const save = useMutation({
    mutationFn: () => {
      const input = { title, service: service.trim() || null, body };
      return runbook ? api.updateRunbook(runbook.id, input) : api.createRunbook(input);
    },
    onSuccess: async (saved) => {
      await client.invalidateQueries({ queryKey: ["runbooks"] });
      done?.();
      await navigate(`/runbooks/${saved.id}`);
    },
  });
  return (
    <form
      className="detail editor"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <h1>{runbook ? "Edit runbook" : "New runbook"}</h1>
      <label>
        Title
        <input required maxLength={120} value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label>
        Service (optional)
        <input maxLength={120} value={service} onChange={(e) => setService(e.target.value)} />
      </label>
      <label>
        Instructions
        <textarea
          required
          rows={18}
          maxLength={50_000}
          value={body}
          onChange={(e) => setBody(e.target.value)}
        />
      </label>
      <p className="hint">
        Start sections with ## and steps with 1. Numbered steps are what analyses suggest.
      </p>
      {save.error && <ErrorNote error={save.error} />}
      <div className="actions">
        <button className="primary" disabled={save.isPending}>
          Save runbook
        </button>
        <button
          type="button"
          className="quiet"
          onClick={() => (done ? done() : void navigate("/runbooks"))}
        >
          Cancel
        </button>
      </div>
    </form>
  );
}
