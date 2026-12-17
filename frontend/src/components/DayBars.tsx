import { useId, useState } from "react";
import { number } from "../format";

interface Point {
  day: string;
  value: number;
}

const label = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });

/** One measure per chart. Alerts and incidents differ by about 30x, so they never share an axis. */
export function DayBars({ title, points }: { title: string; points: Point[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const titleId = useId();
  const peak = Math.max(1, ...points.map((p) => p.value));
  const total = points.reduce((sum, p) => sum + p.value, 0);
  const active = hover === null ? null : points[hover];
  const every = Math.ceil(points.length / 8);
  return (
    <figure className="bars" aria-labelledby={titleId}>
      <figcaption>
        <h2 id={titleId}>{title}</h2>
        <span aria-hidden="true">
          {active ? `${label(active.day)}: ${number(active.value)}` : `${number(total)} in total`}
        </span>
      </figcaption>
      <div className="bars-plot" aria-hidden="true" onPointerLeave={() => setHover(null)}>
        {points.map((p, i) => (
          <div
            key={p.day}
            className={hover === i ? "bar is-hover" : "bar"}
            onPointerEnter={() => setHover(i)}
          >
            <span style={{ height: `${(p.value / peak) * 100}%` }} />
          </div>
        ))}
      </div>
      <div className="bars-axis" aria-hidden="true">
        {points.map((p, i) => (
          <span key={p.day}>{i % every === 0 ? label(p.day) : ""}</span>
        ))}
      </div>
      <table className="sr-only">
        <thead>
          <tr>
            <th>Day</th>
            <th>{title}</th>
          </tr>
        </thead>
        <tbody>
          {points.map((p) => (
            <tr key={p.day}>
              <td>{label(p.day)}</td>
              <td>{p.value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
