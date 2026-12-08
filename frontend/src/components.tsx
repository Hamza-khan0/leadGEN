import { ArrowLeft, ArrowRight, CircleAlert, Leaf } from "lucide-react";
import { useState } from "react";
import type { ReactNode } from "react";

export const PAGE_SIZE = 20;

export function useCursor() {
  const [stack, setStack] = useState([0]);
  const after = stack[stack.length - 1];
  return {
    after,
    page: stack.length,
    next: (cursor: number) => setStack((old) => [...old, cursor]),
    previous: () => setStack((old) => old.length > 1 ? old.slice(0, -1) : old),
  };
}

const dates = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
const times = new Intl.DateTimeFormat(undefined, {
  day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit",
});

export function dateTime(value: string | null, withTime = false): string {
  const time = value ? Date.parse(value) : NaN;
  return Number.isNaN(time) ? "—" : (withTime ? times : dates).format(time);
}

export function externalURL(value: string | null): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

export function externalName(value: string): string {
  const href = externalURL(value);
  return href ? new URL(href).hostname.replace(/^www\./, "") : value;
}

export function SafeLink({ url, children }: { url: string; children?: ReactNode }) {
  const href = externalURL(url);
  return href ? <a className="text-link" href={href} target="_blank" rel="noopener noreferrer">{children ?? url}</a>
    : <span>{children ?? url}</span>;
}

export function Brand() {
  return <div className="brand">
    <span className="brand-icon"><Leaf size={21} strokeWidth={2.3} aria-hidden="true" /></span>
    <span>Lead<span className="brand-gen">GEN</span></span>
  </div>;
}

export function Status({ status }: { status: string }) {
  const positive = ["active", "completed", "delivered", "ready", "succeeded", "ok", "on"];
  const warning = ["uncertain", "waiting", "partial", "partially_succeeded", "running", "processing", "queued", "staged", "preparing"];
  const danger = ["failed", "blocked", "error"];
  const tone = positive.includes(status) ? "positive" : warning.includes(status) ? "warning" : danger.includes(status) ? "danger" : "neutral";
  const label = status === "partially_succeeded" ? "Partial success" : status.replaceAll("_", " ");
  return <span className={"status status-" + tone}><span aria-hidden="true" />{label}</span>;
}

export function deliveryStatus(outbox: string | null, stage: string | null, error?: string | null) {
  if (outbox === "completed") return "delivered";
  if (error || stage === "blocked") return "blocked";
  return outbox ?? stage ?? "pending";
}

export function ErrorNotice({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="error-notice" role="alert">
    <CircleAlert size={17} aria-hidden="true" />
    <span>{message}</span>
    {retry ? <button type="button" className="button button-small" onClick={retry}>Try again</button> : null}
  </div>;
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return <div className="loading" role="status"><span className="spinner" aria-hidden="true" />{label}</div>;
}

export function Empty({ icon, title, description, action }: {
  icon: ReactNode; title: string; description: string; action?: ReactNode;
}) {
  return <div className="empty">
    <div className="empty-icon" aria-hidden="true">{icon}</div>
    <h3>{title}</h3>
    <p>{description}</p>
    {action}
  </div>;
}

export function PageNav({ pager, count, cursor, size = PAGE_SIZE }: {
  pager: ReturnType<typeof useCursor>; count: number; cursor: number; size?: number;
}) {
  return <div className="pagination" aria-label="Pagination" role="navigation">
    <span>{count ? (<><strong>{count}</strong> {count === 1 ? "record" : "records"} on page {pager.page}</>) : "End of results"}</span>
    <div>
      <button type="button" className="button button-small" disabled={pager.page === 1} onClick={pager.previous}>
        <ArrowLeft size={14} aria-hidden="true" /> Previous
      </button>
      <button type="button" className="button button-small" disabled={count < size || cursor <= pager.after}
        onClick={() => pager.next(cursor)}>
        Next <ArrowRight size={14} aria-hidden="true" />
      </button>
    </div>
  </div>;
}

export function PageHeading({ title, description, action }: { title: string; description: string; action?: ReactNode }) {
  return <div className="page-heading"><div><h1>{title}</h1><p>{description}</p></div>{action}</div>;
}
