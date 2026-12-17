import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type Overview } from "../api";
import { DayBars } from "../components/DayBars";
import { Empty, ErrorNote } from "../components/ui";
import { duration, number, percent, plural } from "../format";

const RANGES = [7, 30, 90];

export default function InsightsPage() {
  const [days, setDays] = useState(7);
  const query = useQuery({
    queryKey: ["overview", days],
    queryFn: () => api.overview(days),
    placeholderData: (old) => old,
  });
  return (
    <div className="page">
      <header className="page-head">
        <h1>Insights</h1>
        <div className="tabs" role="group" aria-label="Period">
          {RANGES.map((d) => (
            <button key={d} aria-pressed={days === d} onClick={() => setDays(d)}>
              {d} days
            </button>
          ))}
        </div>
      </header>
      {query.error && <ErrorNote error={query.error} retry={() => void query.refetch()} />}
      {query.isPending && <p>Loading</p>}
      {query.data &&
        (query.data.alerts === 0 ? (
          <Empty title="No alerts in this period">
            <p>Create an API key in Settings, then send your first alert.</p>
          </Empty>
        ) : (
          <Report data={query.data} />
        ))}
    </div>
  );
}

function Report({ data }: { data: Overview }) {
  const rated = data.helpful + data.not_helpful;
  const top = Math.max(1, ...data.top_services.map((s) => Number(s.incidents)));
  return (
    <>
      <p className="headline">
        {plural(data.alerts, "alert")} became {plural(data.incidents, "incident")}. That is{" "}
        {percent(data.noise_reduction)} fewer things to look at.
      </p>
      <dl className="facts">
        <div>
          <dt>Median time to acknowledge</dt>
          <dd>{duration(data.median_ack_seconds)}</dd>
        </div>
        <div>
          <dt>Median time to resolve</dt>
          <dd>{duration(data.median_resolve_seconds)}</dd>
        </div>
        <div>
          <dt>Alert to incident, 95th percentile</dt>
          <dd>
            {data.correlation_p95_ms === null
              ? "No live data"
              : `${number(Math.round(data.correlation_p95_ms))} ms`}
          </dd>
        </div>
        <div>
          <dt>Analyses rated helpful</dt>
          <dd>{rated ? `${data.helpful} of ${rated}` : "None rated"}</dd>
        </div>
      </dl>
      <div className="charts">
        <DayBars
          title="Alerts per day"
          points={data.by_day.map((d) => ({ day: d.day, value: d.alerts }))}
        />
        <DayBars
          title="Incidents per day"
          points={data.by_day.map((d) => ({ day: d.day, value: d.incidents }))}
        />
      </div>
      <section>
        <h2>Where incidents start</h2>
        <ul className="ranked">
          {data.top_services.map((s) => (
            <li key={s.service}>
              <span>{s.service}</span>
              <span className="track" aria-hidden="true">
                <span style={{ width: `${(Number(s.incidents) / top) * 100}%` }} />
              </span>
              <span className="num">{s.incidents}</span>
            </li>
          ))}
        </ul>
      </section>
      <p className="hint">
        {number(data.analyses)} {data.analyses === 1 ? "analysis" : "analyses"} written,{" "}
        {data.claude_share
          ? `${percent(data.claude_share)} by Claude, using ${number(data.tokens)} tokens`
          : "all by built-in rules"}
        . Days are in UTC.
      </p>
    </>
  );
}
