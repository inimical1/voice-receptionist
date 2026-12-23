/** Small typed helpers around the FastAPI backend (proxied through /api/*). */

export type AuthUser = { id: string; email: string; full_name: string };

export type ServiceItem = { name: string; duration_minutes: number; price_inr: number };
export type FaqItem = { question: string; answer: string };

export type WorkspaceConfig = {
  business: {
    name: string;
    type: string;
    timezone: string;
    languages: string[];
    hours: Record<string, string>;
  };
  services: ServiceItem[];
  faqs: FaqItem[];
  handoff_message: string;
  tone: string;
  business_id?: string;
};

export type VoiceSettings = { pipeline?: string; voice?: string };

export type Workspace = {
  id: string;
  owner_id: string;
  business_name: string;
  business_type: string;
  config: WorkspaceConfig;
  voice_settings: VoiceSettings;
  created_at: string;
  updated_at: string;
};

export type Appointment = {
  id: number;
  business_id: string;
  service: string;
  start_ts: string;
  end_ts: string;
  customer_name: string;
  customer_phone: string;
  status: string;
  created_at: string;
};

export type CallRecord = {
  call_id: string;
  business_id: string;
  transport: string;
  started_at: string;
  ended_at: string | null;
  duration_s: number;
  language: string | null;
  turn_count: number;
  barge_in_count: number;
  avg_response_ms: number | null;
  status: string;
  tools_used: Array<{ name: string; ok: boolean; summary: string }>;
  transcript: Array<{ role: string; text: string; language?: string | null; ts?: string }>;
  handoff_summary: string | null;
};

export type PhoneNumber = {
  id: number;
  workspace_id: string;
  e164: string;
  provider: string;
  provider_sid: string | null;
  status: string;
  created_at: string;
};

export type PublicContext = {
  id: string;
  name: string;
  type: string;
  timezone: string;
  languages: string[];
  hours: Record<string, string>;
  services: ServiceItem[];
  faqs: FaqItem[];
  handoff_message: string;
  tone: string;
};

async function jsonOrThrow<T>(res: Response): Promise<T> {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || "Request failed");
    throw new Error(detail);
  }
  return data as T;
}

export async function apiGet<T>(url: string): Promise<T> {
  return jsonOrThrow<T>(await fetch(url, { credentials: "include", cache: "no-store" }));
}

export async function apiSend<T>(url: string, method: string, body?: unknown): Promise<T> {
  return jsonOrThrow<T>(
    await fetch(url, {
      method,
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  );
}

export const api = {
  me: () => apiGet<{ authenticated: boolean; user: AuthUser | null }>("/api/auth/me"),
  login: (email: string, password: string) =>
    apiSend<{ ok: boolean; user: AuthUser }>("/api/auth/login", "POST", { email, password }),
  register: (email: string, full_name: string, password: string) =>
    apiSend<{ ok: boolean; user: AuthUser }>("/api/auth/register", "POST", { email, full_name, password }),
  logout: () => apiSend<{ ok: boolean }>("/api/auth/logout", "POST"),
  contexts: () => apiGet<{ active_context: string; contexts: PublicContext[] }>("/api/contexts"),
  workspaces: () => apiGet<{ workspaces: Workspace[] }>("/api/workspaces"),
  createWorkspace: (config: WorkspaceConfig, voice_settings: VoiceSettings) =>
    apiSend<{ ok: boolean; workspace: Workspace }>("/api/workspaces", "POST", { config, voice_settings }),
  updateWorkspace: (id: string, config: WorkspaceConfig, voice_settings: VoiceSettings) =>
    apiSend<{ ok: boolean; workspace: Workspace }>(`/api/workspaces/${encodeURIComponent(id)}`, "PUT", {
      config,
      voice_settings,
    }),
  deleteWorkspace: (id: string) =>
    apiSend<{ ok: boolean }>(`/api/workspaces/${encodeURIComponent(id)}`, "DELETE"),
  appointments: (id: string) =>
    apiGet<{ appointments: Appointment[] }>(`/api/workspaces/${encodeURIComponent(id)}/appointments`),
  cancelAppointment: (id: string, appointmentId: number) =>
    apiSend<{ ok: boolean }>(
      `/api/workspaces/${encodeURIComponent(id)}/appointments/${appointmentId}/cancel`,
      "POST"
    ),
  calls: (id: string) => apiGet<{ calls: CallRecord[] }>(`/api/workspaces/${encodeURIComponent(id)}/calls`),
  phoneNumbers: (id: string) =>
    apiGet<{ numbers: PhoneNumber[] }>(`/api/workspaces/${encodeURIComponent(id)}/phone`),
  provisionPhone: (id: string, areaCode?: string) =>
    apiSend<{ ok: boolean; number: PhoneNumber }>(
      `/api/workspaces/${encodeURIComponent(id)}/phone`,
      "POST",
      { area_code: areaCode || undefined }
    ),
};
