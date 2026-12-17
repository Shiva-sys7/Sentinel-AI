import type { ReactNode } from "react";

/**
 * Renders the small part of Markdown that runbooks use: headings, lists and paragraphs.
 * It builds React elements and never HTML strings, so runbook text cannot inject markup.
 */
export function Prose({ text }: { text: string }) {
  const out: ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const closeList = () => {
    if (!list) return;
    const items = list.items.map((item, i) => <li key={i}>{item}</li>);
    out.push(list.ordered ? <ol key={out.length}>{items}</ol> : <ul key={out.length}>{items}</ul>);
    list = null;
  };
  for (const line of text.split("\n")) {
    const item = /^\s*(?:(\d+)\.|[-*])\s+(.+)$/.exec(line);
    if (item?.[2]) {
      const ordered = item[1] !== undefined;
      if (list && (list as { ordered: boolean }).ordered !== ordered) closeList();
      list ??= { ordered, items: [] };
      list.items.push(item[2]);
      continue;
    }
    closeList();
    const heading = /^#{1,6}\s+(.+)$/.exec(line);
    if (heading) out.push(<h3 key={out.length}>{heading[1]}</h3>);
    else if (line.trim()) out.push(<p key={out.length}>{line}</p>);
  }
  closeList();
  return <div className="prose">{out}</div>;
}
