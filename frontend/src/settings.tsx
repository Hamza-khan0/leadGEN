import { FileText, MessageSquareText, Settings2 } from "lucide-react";
import { useRef, useState } from "react";
import { endpoint, request, useRemote } from "./api";
import type { AgentSettings } from "./api";
import { dateTime, Empty, ErrorNotice, Loading, PageHeading } from "./components";

const agents = [
  { key: "summary", label: "Summary agent", icon: FileText, description: "Add a brief, source-backed summary and explain why the lead matches." },
  { key: "drafting", label: "Drafting agent", icon: MessageSquareText, description: "Include a first-contact draft for you to review." },
] as const;

export function Settings({ chat, version, refresh }: { chat: string; version: number; refresh: () => void }) {
  const url = endpoint("settings", { chat_id: chat });
  const state = useRemote<AgentSettings>(chat ? url : null, version);
  const [saved, setSaved] = useState<{ version: number; settings: AgentSettings } | null>(null);
  const [saving, setSaving] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const pending = useRef(false);
  const current = saved?.version === version ? saved.settings : state.data;

  async function update(key: keyof AgentSettings, enabled: boolean) {
    if (pending.current) return;
    pending.current = true;
    setSaving(key);
    setError("");
    setFeedback("");
    try {
      const settings = await request<AgentSettings>(url, { method: "PATCH", body: JSON.stringify({ [key]: enabled }) });
      setSaved({ version, settings });
      setFeedback((key === "summary" ? "Summary agent" : "Drafting agent") + (settings[key].enabled ? " enabled." : " disabled."));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The change could not be saved.");
    } finally {
      pending.current = false;
      setSaving("");
    }
  }

  return <>
    <PageHeading title="Agent settings" description="Choose what future lead messages include for each WhatsApp chat." />
    <section className="card settings-card">
      <div className="card-title"><h2>Message content</h2>{chat ? <span className="card-label">{chat}</span> : null}</div>
      {!chat ? <Empty icon={<Settings2 size={26} />} title="Choose a chat"
        description="Select an authorized WhatsApp chat in the workspace header to change its agent settings." /> : null}
      {state.loading ? <Loading label="Loading agent settings…" /> : null}
      {state.error || error ? <ErrorNotice message={state.error || error} retry={state.error ? refresh : undefined} /> : null}
      {current ? <>
        {agents.map(({ key, label, description, icon: Icon }) => {
          const setting = current[key];
          return <div className="setting-row" key={key}>
            <span className="metric-icon green"><Icon size={20} aria-hidden="true" /></span>
            <div className="setting-info"><h3>{label}</h3><p id={"setting-" + key}>{description}</p>
              {setting.updated_at ? <small>Updated {dateTime(setting.updated_at, true)}</small> : null}</div>
            <button type="button" role="switch" className="switch" aria-checked={setting.enabled}
              aria-label={label} aria-describedby={"setting-" + key} disabled={Boolean(saving)}
              onClick={() => void update(key, !setting.enabled)}>
              <span className="switch-text">{saving === key ? "Saving…" : setting.enabled ? "On" : "Off"}</span>
              <span className="switch-track" aria-hidden="true"><span /></span>
            </button>
          </div>;
        })}
        <div className="settings-footer">
          <p>{!current.summary.enabled && !current.drafting.enabled
            ? "New lead messages will contain raw lead details and sources."
            : "Agent choices are saved when a new lead enters packaging."}</p>
          <span role="status" className="inline-feedback">{feedback}</span>
        </div>
      </> : null}
    </section>
  </>;
}
