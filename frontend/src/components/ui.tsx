import type { ReactNode } from "react";
import type { Severity, Status } from "../api";

const STATUS: Record<Status, string> = {
  open: "Open",
  acknowledged: "Acknowledged",
  resolved: "Resolved",
};

const SEVERITY: Record<Severity, string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
};

export function SeverityTag({ value }: { value: Severity }) {
  return (
    <span className={`sev sev-${value}`}>
      <SeverityMark value={value} />
      {SEVERITY[value]}
    </span>
  );
}

/** Bars, not just colour: the level is readable without seeing hue. */
function SeverityMark({ value }: { value: Severity }) {
  const level = { low: 1, medium: 2, high: 3, critical: 4 }[value];
  return (
    <svg viewBox="0 0 16 12" width="16" height="12" aria-hidden="true">
      {[0, 1, 2, 3].map((i) => (
        <rect
          key={i}
          x={i * 4}
          y={9 - i * 3}
          width="3"
          height={3 + i * 3}
          fill="currentColor"
          opacity={i < level ? 1 : 0.22}
        />
      ))}
    </svg>
  );
}

export function StatusTag({ value }: { value: Status }) {
  return <span className={`status status-${value}`}>{STATUS[value]}</span>;
}

export function ErrorNote({ error, retry }: { error: Error; retry?: () => void }) {
  return (
    <div className="error" role="alert">
      <p>{error.message}</p>
      {retry && <button onClick={retry}>Try again</button>}
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <h2>{title}</h2>
      {children}
    </div>
  );
}
