import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";
import { api, type Analysis, type Feedback } from "../api";
import { ago, plural } from "../format";
import { useCanRespond, useNow } from "../hooks";
import { ErrorNote } from "./ui";

interface Props {
  incidentId: string;
  analysis: Analysis | null;
  pending: boolean;
}

export function AnalysisPanel({ incidentId, analysis, pending }: Props) {
  const client = useQueryClient();
  const canRespond = useCanRespond();
  const now = useNow();
  const refresh = () => client.invalidateQueries({ queryKey: ["incident", incidentId] });
  const rerun = useMutation({ mutationFn: () => api.analyze(incidentId), onSuccess: refresh });
  const rate = useMutation({
    mutationFn: (v: { id: string; feedback: Feedback }) =>
      api.rateAnalysis(incidentId, v.id, v.feedback),
    onSuccess: refresh,
  });
  const busy = pending || rerun.isPending;
  const error = rerun.error ?? rate.error;

  return (
    <section className="analysis" aria-labelledby="analysis-title" aria-busy={busy}>
      <div className="section-head">
        <h2 id="analysis-title">Likely cause</h2>
        {canRespond && (
          <button className="quiet" disabled={busy} onClick={() => rerun.mutate()}>
            {busy ? "Analysing" : "Analyse again"}
          </button>
        )}
      </div>
      {!analysis && <p>{busy ? "Reading the alerts and runbooks." : "No analysis yet."}</p>}
      {analysis && (
        <>
          <p className="lead">{analysis.summary}</p>
          <p>{analysis.root_cause}</p>
          {analysis.steps.length > 0 && (
            <>
              <h3>What to do</h3>
              <ol>
                {analysis.steps.map((step, i) => (
                  <li key={i}>{step}</li>
                ))}
              </ol>
            </>
          )}
          {analysis.citations.length > 0 && (
            <p>
              Based on{" "}
              {analysis.citations.map((c, i) => (
                <span key={`${c.runbook_id}${c.section}`}>
                  {i > 0 && ", "}
                  <Link to={`/runbooks/${c.runbook_id}`}>{c.title}</Link> ({c.section})
                </span>
              ))}
            </p>
          )}
          <p className="hint">
            {analysis.provider === "claude"
              ? `Written by Claude (${analysis.model}), ${Math.round(analysis.confidence * 100)}% confident.`
              : "Written by built-in rules, not an AI model."}{" "}
            Covers {plural(analysis.alerts_seen, "alert")}, {ago(analysis.created_at, now)}.
            {analysis.fallback_reason && ` ${analysis.fallback_reason}.`}
          </p>
          {canRespond && (
            <div className="rate" role="group" aria-label="Was this analysis helpful?">
              <span>Was this helpful?</span>
              {(["helpful", "not_helpful"] as const).map((value) => (
                <button
                  key={value}
                  className="quiet"
                  aria-pressed={analysis.feedback === value}
                  disabled={rate.isPending}
                  onClick={() => rate.mutate({ id: analysis.id, feedback: value })}
                >
                  {value === "helpful" ? "Yes" : "No"}
                </button>
              ))}
            </div>
          )}
        </>
      )}
      {error && <ErrorNote error={error} />}
    </section>
  );
}
