import "@fontsource-variable/dm-sans";
import "./style.css";
import {
  CalendarClock, ChevronRight, Database, LockKeyhole, LogOut, RefreshCw, Send, Settings2, UsersRound,
} from "lucide-react";
import { StrictMode, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { APIError, request } from "./api";
import type { Session } from "./api";
import { Brand, ErrorNotice, Loading } from "./components";
import { CampaignRecord, Campaigns } from "./campaigns";
import { Delivery, DeliveryRecord } from "./delivery";
import { LeadDirectory, LeadRecord } from "./leads";
import { Settings } from "./settings";

const sections = [
  { key: "leads", label: "Leads", icon: UsersRound },
  { key: "campaigns", label: "Campaigns", icon: CalendarClock },
  { key: "delivery", label: "Delivery", icon: Send },
  { key: "settings", label: "Settings", icon: Settings2 },
] as const;
const recordId = /^[a-f0-9]{32}$/;

function readRoute() {
  const [path, query] = window.location.hash.slice(1).split("?");
  const [, name, id] = path.split("/");
  const section = sections.find((item) => item.key === name) ?? sections[0];
  const filters = new URLSearchParams(query);
  const campaign = filters.get("campaign") ?? "";
  const delivery = filters.get("status") ?? "";
  return {
    section, id: id && recordId.test(id) ? id : "", campaign: recordId.test(campaign) ? campaign : "",
    delivery: ["pending", "delivered", "attention"].includes(delivery) ? delivery : "",
  };
}

function Login({ onLogin, expired }: { onLogin: (session: Session) => void; expired: boolean }) {
  const [email, setEmail] = useState("");
  const [secret, setSecret] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const session = await request<Session>("/session/login", { method: "POST", body: JSON.stringify({ email, password: secret }) });
      setSecret("");
      onLogin(session);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Sign-in could not be completed.");
    } finally {
      setBusy(false);
    }
  }

  return <main className="login-page">
    <section className="login-card" aria-labelledby="login-heading">
      <div className="login-brand"><Brand /></div>
      <div className="login-content">
        <span className="login-lock"><LockKeyhole size={21} aria-hidden="true" /></span>
        <h1 id="login-heading">Sign in to LeadGEN</h1>
        <p>{expired ? "Your session expired. Sign in to continue." : "Enter your email and password to open this workspace."}</p>
        <form onSubmit={(event) => void submit(event)}>
          <label htmlFor="dashboard-email">Email</label>
          <input id="dashboard-email" type="email" autoComplete="username" required maxLength={254}
            value={email} onChange={(event) => setEmail(event.target.value)} />
          <label htmlFor="dashboard-password">Dashboard password</label>
          <input id="dashboard-password" type="password" autoComplete="current-password" required maxLength={256}
            value={secret} onChange={(event) => setSecret(event.target.value)} />
          {error ? <ErrorNotice message={error} /> : null}
          <button type="submit" className="button primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        </form>
      </div>
    </section>
  </main>;
}

function Workspace({ session, onLogout }: { session: Session; onLogout: () => void }) {
  const [route, setRoute] = useState(readRoute);
  const [chat, setChat] = useState("");
  const [version, setVersion] = useState(0);
  const [status, setStatus] = useState("");
  const [signingOut, setSigningOut] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  const main = useRef<HTMLElement>(null);
  const { section, id, campaign, delivery } = route;

  useEffect(() => {
    function onNavigate() {
      setRoute(readRoute());
      main.current?.focus();
    }
    window.addEventListener("hashchange", onNavigate);
    return () => window.removeEventListener("hashchange", onNavigate);
  }, []);

  function refresh() {
    setVersion((old) => old + 1);
    setStatus("Refreshing workspace data.");
  }

  function selectChat(value: string) {
    setChat(value);
    if (id) location.hash = "/" + section.key;
  }

  async function signOut() {
    if (signingOut) return;
    setSigningOut(true);
    setLogoutError("");
    try {
      await request("/session/logout", { method: "POST" });
      onLogout();
    } catch (reason) {
      if (reason instanceof APIError && reason.status === 401) onLogout();
      else setLogoutError("Sign-out could not be completed. Try again.");
    } finally {
      setSigningOut(false);
    }
  }

  return <div className="app-shell">
    <a href="#main-content" className="skip-link" onClick={(event) => { event.preventDefault(); main.current?.focus(); }}>Skip to content</a>
    <aside className="sidebar">
      <a href="#/leads" className="brand-link" aria-label="LeadGEN home"><Brand /></a>
      <div className="sidebar-body">
        <p className="nav-label">Workspace</p>
        <nav aria-label="Workspace">
          {sections.map(({ key, label, icon: Icon }) => <a key={key} href={"#/" + key} className="nav-item"
            aria-current={section.key === key ? "page" : undefined}>
            <Icon size={19} aria-hidden="true" /><span>{label}</span>{section.key === key ? <ChevronRight size={16} aria-hidden="true" className="nav-arrow" /> : null}
          </a>)}
        </nav>
      </div>
      <div className="sidebar-bottom">
        <div className="local-card"><Database size={17} aria-hidden="true" /><div><strong>Local workspace</strong><span>SQLite database</span></div></div>
        <button type="button" className="sign-out" disabled={signingOut} onClick={() => void signOut()}>
          <LogOut size={18} aria-hidden="true" /> {signingOut ? "Signing out…" : "Sign out"}
        </button>
      </div>
    </aside>
    <div className="workspace">
      <header className="topbar">
        <div className="breadcrumb"><span>Workspace</span><ChevronRight size={15} aria-hidden="true" />
          {id ? <a href={"#/" + section.key}>{section.label}</a> : <strong>{section.label}</strong>}
        </div>
        <div className="workspace-tools">
          <label className="chat-select"><span>WhatsApp chat</span>
            <select aria-label="WhatsApp chat" value={chat} onChange={(event) => selectChat(event.target.value)}>
              <option value="">All authorized chats</option>
              {session.chats.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </label>
          <button type="button" className="button top-refresh" aria-label="Refresh dashboard" onClick={refresh}>
            <RefreshCw size={16} aria-hidden="true" /><span>Refresh</span></button>
        </div>
      </header>
      <main className="workspace-content" id="main-content" tabIndex={-1} ref={main}>
        <span className="sr-only" aria-live="polite">{status}</span>
        {logoutError ? <ErrorNotice message={logoutError} /> : null}
        {section.key === "leads" ? (id ? <LeadRecord key={id} id={id} version={version} refresh={refresh} />
          : <LeadDirectory key={campaign} chat={chat} version={version} campaign={campaign} refresh={refresh} />) : null}
        {section.key === "campaigns" ? (id ? <CampaignRecord key={id} id={id} version={version} refresh={refresh} />
          : <Campaigns key={chat} chat={chat} version={version} refresh={refresh} />) : null}
        {section.key === "delivery" ? (id ? <DeliveryRecord key={id} id={id} version={version} refresh={refresh} />
          : <Delivery key={JSON.stringify([chat, delivery])} chat={chat} version={version} refresh={refresh} filter={delivery} />) : null}
        {section.key === "settings" ? <Settings key={chat} chat={chat || (session.chats.length === 1 ? session.chats[0] : "")}
          version={version} refresh={refresh} /> : null}
      </main>
    </div>
  </div>;
}

function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(true);
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    function onExpired() {
      setSession(null);
      setExpired(true);
    }
    window.addEventListener("leadgen-session-expired", onExpired);
    request<Session>("/session", { signal: controller.signal }).then(
      (value) => { if (!controller.signal.aborted) setSession(value); },
      () => {},
    ).finally(() => { if (!controller.signal.aborted) setChecking(false); });
    return () => {
      controller.abort();
      window.removeEventListener("leadgen-session-expired", onExpired);
    };
  }, []);

  if (checking) return <div className="startup"><Loading label="Opening workspace…" /></div>;
  if (session) return <Workspace session={session} onLogout={() => { setExpired(false); setSession(null); }} />;
  return <Login onLogin={setSession} expired={expired} />;
}

const root = document.getElementById("root");
if (!root) throw new Error("Dashboard root is missing");
createRoot(root).render(<StrictMode><App /></StrictMode>);
