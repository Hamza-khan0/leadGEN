import { useEffect, useState } from "react";

export type LeadFields = {
  name: string;
  location: string | null;
  website: string | null;
  business_email: string | null;
  business_phone: string | null;
};
export type Lead = {
  id: string;
  chat_id: string;
  lead: LeadFields;
  first_seen: string;
  last_seen: string;
  package_id: string | null;
  package_status: string | null;
  outbound_status: string | null;
  error_code: string | null;
};
export type Evidence = { sequence: number; campaign_id: string; source_url: string; observed_at: string };
export type Package = {
  id: string;
  chat_id: string;
  campaign_id: string;
  lead_id: string;
  lead: LeadFields;
  status: string;
  summary_job_id: string;
  summary_status: string;
  summary_enabled: boolean;
  drafting_job_id: string;
  drafting_status: string;
  drafting_enabled: boolean;
  outbound_status: string | null;
  outbound_error_code: string | null;
  error_code: string | null;
  payload: string | null;
  provider_message_id: string | null;
  created_at: string;
  updated_at: string;
};
export type LeadDetail = Lead & {
  requested_id: string;
  package: Package | null;
  observations: Evidence[];
  next_observation_cursor: number;
};
export type Campaign = {
  campaign: {
    campaign_id: string;
    chat_id: string;
    created_at: string;
    activation_ready: boolean;
    handoffs: { consumer: string; status: string; error_code: string | null }[];
    plan: {
      business_type: string;
      locations: string[];
      sources: { reference: string; kind: string; origin: string; reason: string }[];
      max_leads_per_run: number;
      schedule: {
        timezone: string;
        start_date_local: string;
        end_date_local: string;
        runs_per_day: number;
        run_times_local: string[];
      };
    };
  };
  schedule: { status: string; next_run_at: string | null } | null;
};
export type Run = {
  id: string;
  status: string;
  scheduled_at: string;
  attempts: number;
  coalesced_slots: number;
  error_code: string | null;
  counts: { discovered: number; added: number; matched: number } | null;
};
export type RunSource = { seed_url: string; source_index: number; status: string; pages: number; error_code: string | null };
export type Stats = { leads: number; active_campaigns: number; pending: number; delivered: number };
export type AgentSettings = Record<"summary" | "drafting", { enabled: boolean; updated_at: string | null }>;
export type SummaryJob = { summary: { summary: string; match_reason: string } | null };
export type DraftingJob = { draft: { message: string } | null };
export type Session = { chats: string[] };
type Query = Record<string, string | number | undefined>;

export class APIError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export function endpoint(path: string, values: Query = {}): string {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(values)) {
    if (value !== "" && value !== undefined) query.set(name, String(value));
  }
  return "/data/" + path + (query.size ? "?" + query.toString() : "");
}

export async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(url, { ...options, credentials: "same-origin", headers: {
    Accept: "application/json", ...(options.body ? { "Content-Type": "application/json" } : {}),
  } });
  if (response.status === 401 && url.startsWith("/data/")) {
    window.dispatchEvent(new Event("leadgen-session-expired"));
  }
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new APIError(response.status, "The dashboard received an unexpected response.");
  }
  const body = await response.json();
  if (!response.ok) {
    throw new APIError(response.status, typeof body?.error === "string" ? body.error : "The request did not complete.");
  }
  return body as T;
}

export function useRemote<T>(url: string | null, version: number) {
  type Result = { url: string; version: number; data: T | null; error: string };
  const [result, setResult] = useState<Result | null>(null);
  useEffect(() => {
    if (url === null) return;
    const controller = new AbortController();
    request<T>(url, { signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setResult({ url, version, data, error: "" }); },
      (error: unknown) => {
        if (!controller.signal.aborted) setResult({
          url, version, data: null, error: error instanceof Error ? error.message : "The request did not complete.",
        });
      },
    );
    return () => controller.abort();
  }, [url, version]);
  const current = result?.url === url && result.version === version ? result : null;
  return { data: current?.data ?? null, error: current?.error ?? "", loading: url !== null && current === null };
}
