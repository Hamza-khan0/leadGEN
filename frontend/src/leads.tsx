import {
  ArrowLeft, ArrowRight, CalendarClock, Check, CircleCheck, Clipboard,
  ExternalLink, ListFilter, MessageSquareText, Search, Send, UsersRound,
} from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";
import { endpoint, useRemote } from "./api";
import type { Campaign, DraftingJob, Lead, LeadDetail, LeadFields, Stats, SummaryJob } from "./api";
import {
  dateTime, deliveryStatus, Empty, ErrorNotice, externalName, Loading, PAGE_SIZE,
  PageHeading, PageNav, SafeLink, Status, useCursor,
} from "./components";

const metrics = [
  { label: "Total leads", icon: UsersRound, key: "leads", destination: "#/leads", tone: "green" },
  { label: "Active campaigns", icon: CalendarClock, key: "active_campaigns", destination: "#/campaigns", tone: "blue" },
  { label: "Pending delivery", icon: Send, key: "pending", destination: "#/delivery?status=pending", tone: "amber" },
  { label: "Delivered leads", icon: CircleCheck, key: "delivered", destination: "#/delivery?status=delivered", tone: "green" },
] as const;
const numbers = new Intl.NumberFormat();

function Metrics({ chat, version }: { chat: string; version: number }) {
  const state = useRemote<Stats>(endpoint("dashboard/stats", { chat_id: chat }), version);
  return <>
    <div className="metrics" aria-label="Workspace totals" aria-busy={state.loading}>
      {metrics.map(({ label, icon: Icon, key, destination, tone }) =>
        <a key={key} className="metric card" href={destination}>
          <div className="metric-top"><span className={"metric-icon " + tone}><Icon size={19} aria-hidden="true" /></span>
            <ArrowRight size={15} aria-hidden="true" className="metric-arrow" /></div>
          <span className="metric-value">{state.data ? numbers.format(state.data[key]) : "—"}</span>
          <span className="metric-label">{label}</span>
        </a>)}
    </div>
    {state.error ? <ErrorNotice message={state.error} /> : null}
  </>;
}

type Filters = { search: string; campaign: string; source: string; date: string };
const noFilters: Filters = { search: "", campaign: "", source: "", date: "" };

export function LeadDirectory({ chat, version, campaign, refresh }: {
  chat: string; version: number; campaign: string; refresh: () => void;
}) {
  const [showFilters, setShowFilters] = useState(Boolean(campaign));
  const [draft, setDraft] = useState<Filters>({ ...noFilters, campaign });
  const [filters, setFilters] = useState<Filters>({ ...noFilters, campaign });
  const filterCount = [filters.campaign, filters.source, filters.date].filter(Boolean).length;
  const text = filters.search || filterCount ? "No matching leads" : "No leads yet";
  const campaignOptions = useRemote<{ campaigns: Campaign[] }>(
    showFilters ? endpoint("campaigns", { chat_id: chat, limit: 100 }) : null, version,
  );
  const options = campaignOptions.data?.campaigns ?? [];
  const currentCampaignAvailable = options.some((item) => item.campaign.campaign_id === draft.campaign);

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFilters({
      search: draft.search.trim(), source: draft.source.trim(), date: draft.date, campaign: draft.campaign.trim(),
    });
  }

  function clear() {
    setDraft(noFilters);
    setFilters(noFilters);
    if (campaign) location.hash = "/leads";
  }

  return <>
    <PageHeading title="Lead directory" description="Review collected leads, source evidence, and WhatsApp delivery." />
    <Metrics chat={chat} version={version} />
    <section className="card leads-card" aria-label="All leads">
      <div className="card-title"><h2>All leads</h2></div>
      <form onSubmit={apply} className="filter-form">
        <div className="filter-bar">
          <label className="input-icon"><Search size={18} aria-hidden="true" />
            <span className="sr-only">Search leads</span>
            <input type="search" placeholder="Search businesses, locations, or contacts…" value={draft.search}
              maxLength={250} onChange={(event) => setDraft({ ...draft, search: event.target.value })} />
          </label>
          <button type="submit" className="button primary">Search</button>
          <button type="button" className="button filter-button" aria-expanded={showFilters} aria-controls="lead-filters"
            onClick={() => setShowFilters(!showFilters)}>
            <ListFilter size={17} aria-hidden="true" /> Filters {filterCount ? <span className="count-pill">{filterCount}</span> : null}
          </button>
          {text === "No matching leads" ? <button type="button" className="button plain" onClick={clear}>Clear</button> : null}
        </div>
        <div className="filter-fields" id="lead-filters" hidden={!showFilters}>
          <label>Campaign <select value={draft.campaign}
            onChange={(event) => setDraft({ ...draft, campaign: event.target.value })}>
            <option value="">All campaigns</option>
            {draft.campaign && !currentCampaignAvailable ? <option value={draft.campaign}>Selected campaign</option> : null}
            {options.map(({ campaign: row }) => <option key={row.campaign_id} value={row.campaign_id}>
              {row.plan.business_type}{row.plan.locations.length ? " · " + row.plan.locations.join(", ") : ""}
            </option>)}
          </select>
            {campaignOptions.error || options.length >= 100 ? <a className="text-link" href="#/campaigns">Browse all campaigns</a> : null}
          </label>
          <label>Exact source URL <input type="url" value={draft.source} maxLength={250} placeholder="https://"
            onChange={(event) => setDraft({ ...draft, source: event.target.value })} /></label>
          <label>Seen since <input type="date" value={draft.date}
            onChange={(event) => setDraft({ ...draft, date: event.target.value })} /></label>
        </div>
      </form>
      <LeadRows key={JSON.stringify([chat, filters])} chat={chat} version={version} filters={filters}
        emptyTitle={text} clear={clear} refresh={refresh} />
    </section>
  </>;
}

function LeadRows({ chat, version, filters, emptyTitle, clear, refresh }: {
  chat: string; version: number; filters: Filters; emptyTitle: string; clear: () => void; refresh: () => void;
}) {
  const pager = useCursor();
  const chosenDate = filters.date ? new Date(filters.date + "T00:00:00") : null;
  const seenSince = chosenDate && !Number.isNaN(chosenDate.getTime()) ? chosenDate.toISOString() : undefined;
  const state = useRemote<{ leads: Lead[]; next_cursor: number }>(endpoint("leads", {
    limit: PAGE_SIZE, after: pager.after, chat_id: chat, search: filters.search,
    campaign_id: filters.campaign, source_url: filters.source, seen_since: seenSince,
  }), version);
  const rows = state.data?.leads ?? [];
  return <>
    <div className="table-scroll records-scroll">
      <table role="table">
        <caption className="sr-only">Canonical leads</caption>
        <thead role="rowgroup"><tr role="row"><th scope="col">Business</th><th scope="col">Location</th>
          <th scope="col">Public contact</th><th scope="col">Last seen</th><th scope="col">Delivery</th></tr></thead>
        <tbody role="rowgroup">
          {rows.map((row) => <tr role="row" key={row.id}>
            <td role="cell"><a className="row-link" href={"#/leads/" + row.id}>
              <span className="record-icon" aria-hidden="true">{row.lead.name.slice(0, 1).toUpperCase()}</span>
              <span>{row.lead.name}</span><ArrowRight size={15} aria-hidden="true" />
            </a></td>
            <td role="cell"><span className="mobile-cell-label" aria-hidden="true">Location</span>{row.lead.location || "—"}</td>
            <td role="cell"><span className="mobile-cell-label" aria-hidden="true">Public contact</span><div className="contact-cell">
              <span>{row.lead.business_email || row.lead.business_phone || (row.lead.website ? externalName(row.lead.website) : "—")}</span>
            </div></td>
            <td role="cell" className="nowrap"><span className="mobile-cell-label" aria-hidden="true">Last seen</span>{dateTime(row.last_seen)}</td>
            <td role="cell"><span className="mobile-cell-label" aria-hidden="true">Delivery</span>
              <Status status={deliveryStatus(row.outbound_status, row.package_status, row.error_code)} /></td>
          </tr>)}
        </tbody>
      </table>
    </div>
    {state.loading ? <Loading label="Loading leads…" /> : null}
    {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
    {state.data && rows.length === 0 && pager.page === 1 ? <Empty
      icon={<UsersRound size={26} />}
      title={emptyTitle}
      description={emptyTitle === "No leads yet" ? "Send a request in WhatsApp to start collecting leads." : "Try a different search or clear the filters."}
      action={emptyTitle === "No leads yet" ? <a className="button" href="#/campaigns">
        View campaigns <ArrowRight size={15} aria-hidden="true" /></a>
        : <button type="button" className="button" onClick={clear}>Clear filters</button>}
    /> : null}
    {state.data && (rows.length > 0 || pager.page > 1) ?
      <PageNav pager={pager} count={rows.length} cursor={state.data.next_cursor} /> : null}
  </>;
}

function ContactCard({ lead }: { lead: LeadFields }) {
  return <section className="card detail-card">
    <h2>Lead details</h2>
    <dl className="details">
      <div><dt>Location</dt><dd>{lead.location || "—"}</dd></div>
      <div><dt>Website</dt><dd>{lead.website ? <SafeLink url={lead.website}>{externalName(lead.website)}</SafeLink> : "—"}</dd></div>
      <div><dt>Public email</dt><dd>{lead.business_email || "—"}</dd></div>
      <div><dt>Public phone</dt><dd>{lead.business_phone || "—"}</dd></div>
    </dl>
  </section>;
}

function LeadAgents({ lead, version }: { lead: LeadDetail; version: number }) {
  const job = lead.package;
  const summary = useRemote<SummaryJob>(job?.summary_status === "ready" ? endpoint("summary/jobs/" + job.summary_job_id) : null, version);
  const draft = useRemote<DraftingJob>(job?.drafting_status === "ready" ? endpoint("drafting/jobs/" + job.drafting_job_id) : null, version);
  const [copy, setCopy] = useState("");
  const message = draft.data?.draft?.message;
  async function copyDraft() {
    if (!message) return;
    try {
      await navigator.clipboard.writeText(message);
      setCopy("Draft copied.");
    } catch {
      setCopy("Copy is unavailable. Select the draft text to copy it.");
    }
  }

  return <section className="card detail-card">
    <h2>Summary &amp; draft</h2>
    <div className="agent-output">
      <div className="split-line"><h3><MessageSquareText size={16} aria-hidden="true" /> Lead summary</h3>
        {job ? <Status status={job.summary_enabled ? job.summary_status : "off"} /> : null}</div>
      {summary.loading ? <Loading label="Loading summary…" /> : null}
      {summary.error ? <ErrorNotice message={summary.error} /> : null}
      {summary.data?.summary ? <><p>{summary.data.summary.summary}</p><p className="muted">{summary.data.summary.match_reason}</p></> : null}
      {!summary.data && !summary.loading && !summary.error ? <p className="muted">No saved summary.</p> : null}
    </div>
    <div className="agent-output">
      <div className="split-line"><h3><Send size={16} aria-hidden="true" /> Draft for review</h3>
        {job ? <Status status={job.drafting_enabled ? job.drafting_status : "off"} /> : null}</div>
      {draft.loading ? <Loading label="Loading draft…" /> : null}
      {draft.error ? <ErrorNotice message={draft.error} /> : null}
      {message ? <><p className="draft-copy">{message}</p>
        <button type="button" className="button button-small" onClick={() => void copyDraft()}>
          {copy === "Draft copied." ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />} Copy draft
        </button><span className="inline-feedback" role="status">{copy}</span></> : null}
      {!draft.data && !draft.loading && !draft.error ? <p className="muted">No saved draft.</p> : null}
    </div>
  </section>;
}

export function LeadRecord({ id, version, refresh }: { id: string; version: number; refresh: () => void }) {
  const evidencePager = useCursor();
  const state = useRemote<LeadDetail>(endpoint("leads/" + id, { after: evidencePager.after, limit: PAGE_SIZE }), version);
  const record = state.data;
  return <>
    <a className="back-link" href="#/leads"><ArrowLeft size={16} aria-hidden="true" /> Lead directory</a>
    {state.loading ? <Loading label="Loading lead…" /> : null}
    {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
    {record ? <>
      <PageHeading title={record.lead.name} description={"Last seen " + dateTime(record.last_seen, true)}
        action={<Status status={deliveryStatus(record.outbound_status, record.package_status, record.error_code)} />} />
      {record.requested_id !== record.id ? <p className="info-note">This record was merged into the lead shown here.</p> : null}
      <div className="detail-grid">
        <ContactCard lead={record.lead} />
        <section className="card detail-card">
          <h2>WhatsApp delivery</h2>
          <dl className="details">
            <div><dt>Originating chat</dt><dd>{record.chat_id}</dd></div>
            <div><dt>First observed</dt><dd>{dateTime(record.first_seen, true)}</dd></div>
            <div><dt>Message ID</dt><dd>{record.package?.provider_message_id || "—"}</dd></div>
          </dl>
          {record.package ? <a className="text-link" href={"#/delivery/" + record.package.id}>
            View package <ArrowRight size={15} aria-hidden="true" /></a> : null}
        </section>
      </div>
      <LeadAgents key={record.id} lead={record} version={version} />
      <section className="card detail-card">
        <h2>Source evidence</h2>
        {record.observations.length ? <ul className="evidence-list">
          {record.observations.map((source) => <li key={source.sequence}>
            <ExternalLink size={16} aria-hidden="true" />
            <div><SafeLink url={source.source_url} />
              <p>{dateTime(source.observed_at, true)} <span aria-hidden="true">·</span>{" "}
                <a href={"#/campaigns/" + source.campaign_id}>View campaign</a></p></div>
          </li>)}
        </ul> : <p className="muted">No evidence on this page.</p>}
        {record.observations.length >= PAGE_SIZE || evidencePager.page > 1 ?
          <PageNav pager={evidencePager} count={record.observations.length} cursor={record.next_observation_cursor} /> : null}
      </section>
    </> : null}
  </>;
}
