import { useId, useState } from "react";
import type { Spread } from "../api";
import { plural, time } from "../format";

/**
 * One lane per service, in the order each started alerting. Cell strength is the number of
 * alerts in that slice of time, so you can watch a fault move from lane to lane.
 */
export function SpreadChart({ spread, root }: { spread: Spread; root: string | null }) {
  const [hover, setHover] = useState<{ lane: number; bucket: number } | null>(null);
  const [asTable, setAsTable] = useState(false);
  const titleId = useId();
  const start = Date.parse(spread.start);
  const span = Math.max(Date.parse(spread.end) - start, 1000);
  const peak = Math.max(1, ...spread.lanes.flatMap((l) => l.buckets));
  const count = spread.lanes[0]?.buckets.length ?? 1;
  const at = (bucket: number) => time(start + (span * bucket) / count);

  const active = hover && spread.lanes[hover.lane];
  const readout = active
    ? `${active.service}, ${at(hover.bucket)} to ${at(hover.bucket + 1)}: ${plural(active.buckets[hover.bucket] ?? 0, "alert")}`
    : "Stronger colour means more alerts. Point at a lane for counts.";

  return (
    <section className="spread" aria-labelledby={titleId}>
      <div className="section-head">
        <h2 id={titleId}>How it spread</h2>
        <button className="quiet" aria-pressed={asTable} onClick={() => setAsTable(!asTable)}>
          {asTable ? "Show chart" : "Show as table"}
        </button>
      </div>
      {asTable ? (
        <table>
          <thead>
            <tr>
              <th>Service</th>
              <th>First alert</th>
              <th className="num">Alerts</th>
              <th>Calls</th>
            </tr>
          </thead>
          <tbody>
            {spread.lanes.map((l) => (
              <tr key={l.service}>
                <td>{l.service}</td>
                <td>{time(l.first_at)}</td>
                <td className="num">{l.total}</td>
                <td>{l.depends_on.join(", ") || "No affected service"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <>
          <div className="lanes" onPointerLeave={() => setHover(null)} aria-hidden="true">
            {spread.lanes.map((lane, i) => (
              <div className={`lane${lane.service === root ? " is-root" : ""}`} key={lane.service}>
                <div className="lane-name">
                  <strong>{lane.service}</strong>
                  <span>
                    {lane.service === root ? "Likely origin" : `from ${time(lane.first_at)}`}
                  </span>
                </div>
                <svg
                  viewBox={`0 0 ${count} 1`}
                  preserveAspectRatio="none"
                  onPointerMove={(e) => {
                    const box = e.currentTarget.getBoundingClientRect();
                    const bucket = Math.floor(((e.clientX - box.left) / box.width) * count);
                    setHover({ lane: i, bucket: Math.min(count - 1, Math.max(0, bucket)) });
                  }}
                >
                  {lane.buckets.map((n, b) =>
                    n === 0 ? null : (
                      <rect
                        key={b}
                        x={b + 0.06}
                        width={0.88}
                        height={1}
                        fillOpacity={0.3 + 0.7 * (n / peak)}
                      />
                    ),
                  )}
                  {hover?.lane === i && (
                    <rect className="lane-cursor" x={hover.bucket} width={1} height={1} />
                  )}
                </svg>
                <span className="num">{lane.total}</span>
              </div>
            ))}
          </div>
          <div className="lane-axis" aria-hidden="true">
            <span>{time(spread.start)}</span>
            <span>{time(spread.end)}</span>
          </div>
          <p className="hint" aria-hidden="true">
            {readout}
          </p>
          <p className="sr-only">
            {spread.lanes
              .map((l) => `${l.service}: ${plural(l.total, "alert")} from ${time(l.first_at)}`)
              .join(". ")}
          </p>
        </>
      )}
    </section>
  );
}
