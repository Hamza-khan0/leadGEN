import { ArrowLeft, ArrowRight, CalendarClock, MapPin, Play } from "lucide-react";
import { useState } from "react";
import { endpoint, useRemote } from "./api";
import type { Campaign, Run, RunSource } from "./api";
import { dateTime, Empty, ErrorNotice, Loading, PAGE_SIZE, PageHeading, PageNav, SafeLink, Status, useCursor } from "./components";

function campaignStatus(row: Campaign): string {
  return row.schedule?.status ??
    (row.campaign.handoffs.some((handoff) => handoff.status === "failed") ? "blocked" : "preparing");
}

export function Campaigns({ chat, version, refresh }: { chat: string; version: number; refresh: () => void }) {
  const pager = useCursor();
  const state = useRemote<{ campaigns: Campaign[]; next_cursor: number }>(endpoint("campaigns", {
    chat_id: chat, after: pager.after, limit: PAGE_SIZE,
  }), version);
  const rows = state.data?.campaigns ?? [];
  return <>
    <PageHeading title="Campaigns" description="Inspect collection schedules, source plans, and scraper runs." />
    <section className="card">
      <div className="card-title"><h2>Collection campaigns</h2></div>
      {state.loading ? <Loading label="Loading campaigns…" /> : null}
      {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
      {state.data && !rows.length && pager.page === 1 ? <Empty icon={<CalendarClock size={26} />} title="No campaigns yet"
        description="New WhatsApp requests appear here after they have been planned." /> : null}
      {rows.length ? <div className="campaign-list">{rows.map((row) => {
        const { campaign, schedule } = row;
        return <a href={"#/campaigns/" + campaign.campaign_id} className="campaign-row" key={campaign.campaign_id}>
          <span className="record-icon"><CalendarClock size={18} aria-hidden="true" /></span>
          <div><h3>{campaign.plan.business_type}</h3>
            <p><MapPin size={13} aria-hidden="true" />{campaign.plan.locations.join(", ") || "No location filter"}</p></div>
          <Status status={campaignStatus(row)} />
          <div className="campaign-next"><span>Next run</span><strong>{dateTime(schedule?.next_run_at ?? null, true)}</strong></div>
          <ArrowRight className="row-arrow" size={18} aria-hidden="true" />
        </a>;
      })}</div> : null}
      {state.data && (rows.length || pager.page > 1) ?
        <PageNav pager={pager} count={rows.length} cursor={state.data.next_cursor} /> : null}
    </section>
  </>;
}

export function CampaignRecord({ id, version, refresh }: { id: string; version: number; refresh: () => void }) {
  const state = useRemote<Campaign>(endpoint("campaigns/" + id), version);
  const row = state.data;
  return <>
    <a className="back-link" href="#/campaigns"><ArrowLeft size={16} aria-hidden="true" /> Campaigns</a>
    {state.loading ? <Loading label="Loading campaign…" /> : null}
    {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
    {row ? <>
      <PageHeading title={row.campaign.plan.business_type} description={row.campaign.plan.locations.join(", ") || "No location filter"}
        action={<a className="button" href={"#/leads?campaign=" + id}>View campaign leads <ArrowRight size={16} aria-hidden="true" /></a>} />
      <div className="detail-grid">
        <section className="card detail-card">
          <div className="split-line"><h2>Schedule</h2><Status status={campaignStatus(row)} /></div>
          <dl className="details">
            <div><dt>Next run</dt><dd>{dateTime(row.schedule?.next_run_at ?? null, true)}</dd></div>
            <div><dt>Campaign time zone</dt><dd>{row.campaign.plan.schedule.timezone}</dd></div>
            <div><dt>Scheduled times</dt><dd>{row.campaign.plan.schedule.run_times_local.join(", ") || "—"}</dd></div>
            <div><dt>Date range</dt><dd>{row.campaign.plan.schedule.start_date_local} to {row.campaign.plan.schedule.end_date_local}</dd></div>
            <div><dt>Lead cap per run</dt><dd>{row.campaign.plan.max_leads_per_run}</dd></div>
            <div><dt>Originating chat</dt><dd>{row.campaign.chat_id}</dd></div>
          </dl>
        </section>
        <section className="card detail-card">
          <h2>Preparation</h2>
          <ul className="handoff-list">
            {row.campaign.handoffs.map((handoff) => <li key={handoff.consumer}>
              <div><strong>{handoff.consumer === "coding" ? "Scraper" : "Schedule"}</strong>
                {handoff.error_code ? <p>{handoff.error_code.replaceAll("_", " ")}</p> : null}</div>
              <Status status={handoff.status} />
            </li>)}
          </ul>
          <h3>Planned sources</h3>
          <ul className="source-plan">
            {row.campaign.plan.sources.map((source) => <li key={source.reference}>
              {source.kind === "url" ? <SafeLink url={source.reference} /> : <strong>{source.reference}</strong>}
              {source.reason ? <p>{source.reason}</p> : null}
            </li>)}
          </ul>
        </section>
      </div>
    </> : null}
    <RunHistory id={id} version={version} refresh={refresh} />
  </>;
}

function RunHistory({ id, version, refresh }: { id: string; version: number; refresh: () => void }) {
  const pager = useCursor();
  const [runId, setRunId] = useState("");
  const state = useRemote<{ runs: Run[]; next_cursor: number }>(endpoint("campaigns/" + id + "/runs", {
    after: pager.after, limit: PAGE_SIZE,
  }), version);
  const sourceState = useRemote<RunSource[]>(runId ? endpoint("scraper/runs/" + runId + "/sources") : null, version);
  const rows = state.data?.runs ?? [];
  return <section className="card">
    <div className="card-title"><h2>Run history</h2></div>
    {state.loading ? <Loading label="Loading runs…" /> : null}
    {state.error ? <ErrorNotice message={state.error} retry={refresh} /> : null}
    {state.data && !rows.length && pager.page === 1 ? <Empty icon={<Play size={25} />} title="No runs recorded"
      description="Scheduled collection results will appear here." /> : null}
    {rows.length ? <div className="table-scroll run-table" tabIndex={0} role="region" aria-label="Run results table"><table>
      <caption className="sr-only">Campaign scraper runs</caption>
      <thead><tr><th>Scheduled for</th><th>Status</th><th>Found</th><th>Added</th><th>Matched</th><th>Attempts</th><th>Sources</th></tr></thead>
      <tbody>{rows.map((run) => <tr key={run.id}>
        <td className="nowrap">{dateTime(run.scheduled_at, true)}</td>
        <td><Status status={run.status} />{run.error_code ? <small className="table-note">{run.error_code.replaceAll("_", " ")}</small> : null}</td>
        <td>{run.counts?.discovered ?? "—"}</td><td>{run.counts?.added ?? "—"}</td><td>{run.counts?.matched ?? "—"}</td>
        <td>{run.attempts}</td>
        <td><button type="button" className="button button-small" aria-expanded={runId === run.id} aria-controls="run-sources"
          onClick={() => setRunId(runId === run.id ? "" : run.id)}>{runId === run.id ? "Hide" : "Inspect"}</button></td>
      </tr>)}</tbody>
    </table></div> : null}
    <div id="run-sources" hidden={!rows.some((run) => run.id === runId)} className="run-sources">
      <h3>Source results</h3>
      {sourceState.loading ? <Loading label="Loading source results…" /> : null}
      {sourceState.error ? <ErrorNotice message={sourceState.error} retry={refresh} /> : null}
      {sourceState.data?.length ? <ul className="handoff-list">
        {sourceState.data.map((source) => <li key={source.source_index}>
          <div><SafeLink url={source.seed_url} /><p>{source.pages} {source.pages === 1 ? "page" : "pages"}{source.error_code ? " · " + source.error_code.replaceAll("_", " ") : ""}</p></div>
          <Status status={source.status} />
        </li>)}
      </ul> : null}
      {sourceState.data?.length === 0 ? <p className="muted">No source results have been saved for this run.</p> : null}
    </div>
    {state.data && (rows.length || pager.page > 1) ?
      <PageNav pager={pager} count={rows.length} cursor={state.data.next_cursor} /> : null}
  </section>;
}
