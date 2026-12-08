import { ArrowLeft, ArrowRight, Send } from "lucide-react";
import { endpoint, useRemote } from "./api";
import type { Package } from "./api";
import { dateTime, deliveryStatus, Empty, ErrorNotice, Loading, PAGE_SIZE, PageHeading, PageNav, Status, useCursor } from "./components";

const deliveryFilters = [
  { value: "", label: "All" }, { value: "pending", label: "Pending" },
  { value: "delivered", label: "Delivered" }, { value: "attention", label: "Needs attention" },
];

export function Delivery({ chat, version, refresh, filter }: { chat: string; version: number; refresh: () => void; filter: string }) {
  const pager = useCursor();
  const state = useRemote<{ jobs: Package[]; next_cursor: number }>(endpoint("packaging/jobs", {
    chat_id: chat, after: pager.after, limit: PAGE_SIZE, delivery: filter,
  }), version);
  const rows = state.data?.jobs ?? [];
  return <>
    <PageHeading title="WhatsApp delivery" description="Inspect packaged leads and track their delivery to the requesting chat." />
    <section className="card">
      <div className="card-title"><h2>Delivery history</h2></div>
      <nav className="delivery-filters" aria-label="Delivery filters">
        {deliveryFilters.map(({ value, label }) => <a key={value} className="button button-small"
          aria-current={filter === value ? "page" : undefined}
          href={value ? "#/delivery?status=" + value : "#/delivery"}>{label}</a>)}
      </nav>
      {state.loading ? <Loading label="Loading delivery history…" /> : null}
      {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
      {state.data && !rows.length && pager.page === 1 ? <Empty icon={<Send size={26} />}
        title={filter ? "No packages in this status" : "No lead packages yet"}
        description={filter ? "Choose another delivery filter to see more packages." : "A package appears when a lead is forwarded to the agents."} /> : null}
      {rows.length ? <div className="table-scroll records-scroll"><table role="table">
        <caption className="sr-only">WhatsApp lead packages</caption>
        <thead role="rowgroup"><tr role="row"><th scope="col">Lead</th><th scope="col">Destination chat</th>
          <th scope="col">Created</th><th scope="col">Delivery</th></tr></thead>
        <tbody role="rowgroup">{rows.map((job) => <tr role="row" key={job.id}>
          <td role="cell"><a href={"#/delivery/" + job.id} className="row-link"><span>{job.lead.name}</span><ArrowRight size={15} aria-hidden="true" /></a></td>
          <td role="cell"><span className="mobile-cell-label" aria-hidden="true">Destination chat</span>{job.chat_id}</td>
          <td role="cell" className="nowrap"><span className="mobile-cell-label" aria-hidden="true">Created</span>{dateTime(job.created_at, true)}</td>
          <td role="cell"><span className="mobile-cell-label" aria-hidden="true">Delivery</span>
            <Status status={deliveryStatus(job.outbound_status, job.status, job.error_code)} /></td>
        </tr>)}</tbody>
      </table></div> : null}
      {state.data && (rows.length || pager.page > 1) ?
        <PageNav pager={pager} count={rows.length} cursor={state.data.next_cursor} /> : null}
    </section>
  </>;
}

export function DeliveryRecord({ id, version, refresh }: { id: string; version: number; refresh: () => void }) {
  const state = useRemote<Package>(endpoint("packaging/jobs/" + id), version);
  const job = state.data;
  return <>
    <a className="back-link" href="#/delivery"><ArrowLeft size={16} aria-hidden="true" /> Delivery history</a>
    {state.loading ? <Loading label="Loading package…" /> : null}
    {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
    {job ? <>
      <PageHeading title={job.lead.name} description="WhatsApp delivery package"
        action={<Status status={deliveryStatus(job.outbound_status, job.status, job.error_code)} />} />
      <div className="detail-grid">
        <section className="card detail-card">
          <h2>Delivery record</h2>
          <dl className="details">
            <div><dt>Originating chat</dt><dd>{job.chat_id}</dd></div>
            <div><dt>Created</dt><dd>{dateTime(job.created_at, true)}</dd></div>
            <div><dt>Last updated</dt><dd>{dateTime(job.updated_at, true)}</dd></div>
            <div><dt>Message ID</dt><dd>{job.provider_message_id || "—"}</dd></div>
            {job.outbound_error_code || job.error_code ? <div><dt>Delivery note</dt>
              <dd>{(job.outbound_error_code || job.error_code || "").replaceAll("_", " ")}</dd></div> : null}
          </dl>
          <a className="text-link" href={"#/campaigns/" + job.campaign_id}>View campaign <ArrowRight size={15} aria-hidden="true" /></a>
        </section>
        <section className="card detail-card">
          <h2>Agent status</h2>
          <ul className="handoff-list">
            <li><strong>Summary</strong><Status status={job.summary_enabled ? job.summary_status : "off"} /></li>
            <li><strong>Drafting</strong><Status status={job.drafting_enabled ? job.drafting_status : "off"} /></li>
          </ul>
        </section>
      </div>
      <section className="card detail-card">
        <h2>Packaged message</h2>
        {job.payload ? <pre className="message-preview">{job.payload}</pre> : <p className="muted">No message text has been saved.</p>}
      </section>
    </> : null}
  </>;
}
