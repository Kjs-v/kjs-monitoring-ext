/** Typed client for /api/admin/* (Bearer JWT from login or CRM SSO). */
import { session } from "./auth";

export type Role = "owner" | "hr" | "it" | "manager";
export type DeviceState = "OFF_DUTY" | "WORKING" | "BREAK" | "LOCKED";
export type Category = "productive" | "neutral" | "unproductive";

export interface LiveDevice {
  device_id: number;
  hostname: string;
  state: DeviceState;
  online: boolean;
  last_seen_at: string | null;
  last_screenshot_at: string | null;
  agent_version: string | null;
}
export interface LiveEmployee {
  employee_id: string;
  name: string;
  department: string | null;
  status: DeviceState | "NO_DEVICE";
  online: boolean;
  devices: LiveDevice[];
}
export interface TimelineEvent {
  source: "app" | "web";
  started_at: string;
  ended_at: string;
  app_name: string | null;
  window_title: string | null;
  domain: string | null;
  url: string | null;
  is_idle: boolean;
  category: Category | null;
}
export interface OpenItem {
  kind: "window" | "tab" | "program";
  app_name: string | null;
  title: string | null;
  domain: string | null;
  url: string | null;
  system: boolean;
  sound_sec: number;
  started_at: string;
  ended_at: string;
}
export interface TimelineLock {
  id: number;
  closed_at: string;
  reopened_at: string;
  working_gap_min: number;
  status: string;
}
export interface Timeline {
  employee_id: string;
  date: string;
  events: TimelineEvent[];
  locks: TimelineLock[];
}
export interface Shot {
  id: string;
  taken_at: string;
  monitor_count: number;
  /** 1 = first monitor; null = all monitors in this picture */
  monitor: number | null;
  size_kb: number;
  thumb_url: string;
  full_url: string;
}
export interface NamedMinutes {
  name: string;
  minutes: number;
}
export interface DailyReport {
  employee_id: string;
  name: string;
  department: string | null;
  date: string;
  worked_min: number;
  active_min: number;
  idle_min: number;
  productive_min: number;
  neutral_min: number;
  unproductive_min: number;
  productive_pct: number | null;
  unaccounted_min: number;
  lock_count: number;
  screenshot_count: number;
  top_apps: NamedMinutes[];
  top_sites: NamedMinutes[];
}
export interface RangeReport {
  employee_id: string;
  name: string;
  from: string;
  to: string;
  totals: Omit<DailyReport, "employee_id" | "name" | "department" | "date" | "top_apps" | "top_sites">;
  days: DailyReport[];
}
export interface UnlockRequest {
  id: number;
  lock_event_id: number;
  employee_id: string;
  name: string;
  department: string | null;
  hostname: string;
  closed_at: string;
  reopened_at: string;
  working_gap_min: number;
  reason_code: string;
  reason_text: string | null;
  requested_at: string;
  escalated: boolean;
  decision: "approved" | "rejected" | "released" | null;
  decided_at: string | null;
  comment: string | null;
}
export interface Alert {
  id: number;
  type: string;
  created_at: string;
  resolved_at: string | null;
  employee_id: string | null;
  name: string | null;
  device_id: number | null;
  data: Record<string, unknown>;
}
export interface EmployeeRow {
  id: number;
  employee_id: string;
  name: string;
  email: string | null;
  department: string | null;
  status: string;
  devices: { id: number; hostname: string; state: DeviceState; revoked: boolean }[];
}
export interface DeviceRow {
  id: number;
  employee_id: number;
  hostname: string;
  state: DeviceState;
  agent_version: string | null;
  last_seen_at: string | null;
  enrolled_at: string | null;
  revoked_at: string | null;
}
export interface EnrollToken {
  enroll_token: string;
  crm_employee_id: string;
  expires_at: string;
  install_command: string;
}
export interface ConfigState {
  version: string;
  path: string;
  yaml: string;
  error: { message: string; details: unknown } | null;
}
export interface AuditEntry {
  at: string;
  actor: string;
  action: string;
  target: string | null;
  ip: string | null;
  data: Record<string, unknown> | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail?: unknown,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  const token = session.get()?.token;
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(`/api/admin${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new ApiError(0, "Cannot reach the server");
  }
  if (res.status === 401 && path !== "/auth/login") {
    session.clear();
    throw new ApiError(401, "Session expired, please sign in again");
  }
  const text = await res.text();
  const status = res.statusText ? `HTTP ${res.status} ${res.statusText}` : `HTTP ${res.status}`;
  let data;
  try {
    data = text ? JSON.parse(text) : undefined;
  } catch {
    // e.g. an HTML error page from the proxy (502)
    throw new ApiError(res.status, res.ok ? "Unexpected response from server" : status);
  }
  if (!res.ok) {
    const detail = data?.detail;
    const msg = typeof detail === "string" ? detail : (detail?.message ?? (res.statusText || `HTTP ${res.status}`));
    throw new ApiError(res.status, msg, detail);
  }
  return data as T;
}

const q = (params: Record<string, string | number | boolean | undefined>) =>
  "?" +
  Object.entries(params)
    .filter(([, v]) => v !== undefined)
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
    .join("&");

export const api = {
  login: (email: string, password: string) =>
    request<{ access_token: string; role: Role; name: string }>("POST", "/auth/login", { email, password }),
  me: () => request<{ id: number; email: string; name: string; role: Role; employee_id: number | null }>("GET", "/me"),
  liveStatus: () => request<{ employees: LiveEmployee[] }>("GET", "/live-status"),
  employees: () => request<{ employees: EmployeeRow[] }>("GET", "/employees"),
  timeline: (employeeId: string, date: string) => request<Timeline>("GET", `/timeline${q({ employee_id: employeeId, date })}`),
  openItems: (employeeId: string, date: string, kind: OpenItem["kind"] | "", search: string, system: boolean) =>
    request<{ items: OpenItem[]; cut: boolean }>(
      "GET",
      `/open-items${q({ employee_id: employeeId, date, kind: kind || undefined, q: search || undefined, system })}`,
    ),
  screenshots: (employeeId: string, date: string) =>
    request<{ screenshots: Shot[] }>("GET", `/screenshots${q({ employee_id: employeeId, date })}`),
  daily: (employeeId: string, date: string) => request<DailyReport>("GET", `/reports/daily${q({ employee_id: employeeId, date })}`),
  range: (employeeId: string, from: string, to: string) =>
    request<RangeReport>("GET", `/reports/range${q({ employee_id: employeeId, from, to })}`),
  unlockRequests: (status: "pending" | "approved" | "rejected" | "all") =>
    request<{ requests: UnlockRequest[] }>("GET", `/unlock-requests${q({ status })}`),
  decide: (id: number, decision: "approved" | "rejected", comment?: string) =>
    request<{ id: number }>("POST", `/unlock-requests/${id}/decision`, { decision, comment: comment || null }),
  alerts: (openOnly: boolean) => request<{ alerts: Alert[] }>("GET", `/alerts${q({ open_only: openOnly })}`),
  resolveAlert: (id: number, note?: string) => request<{ ok: boolean }>("POST", `/alerts/${id}/resolve`, { note: note || null }),
  devices: () => request<{ devices: DeviceRow[] }>("GET", "/devices"),
  revokeDevice: (id: number) => request<{ ok: boolean }>("POST", `/devices/${id}/revoke`),
  enrollToken: (crmEmployeeId: string, validHours = 72) =>
    request<EnrollToken>("POST", "/enroll-tokens", { crm_employee_id: crmEmployeeId, valid_hours: validHours }),
  config: () => request<ConfigState>("GET", "/config"),
  validateConfig: (yaml: string) => request<{ valid: boolean; message?: string; details?: unknown }>("POST", "/config/validate", { yaml }),
  saveConfig: (yaml: string) => request<{ version: string }>("PUT", "/config", { yaml }),
  effectiveConfig: (employeeId: string) =>
    request<{ employee_id: string; department: string | null; config: unknown; agent_payload: unknown }>(
      "GET",
      `/config/effective${q({ employee_id: employeeId })}`,
    ),
  auditLog: (limit = 300) => request<{ entries: AuditEntry[] }>("GET", `/audit-log${q({ limit })}`),
};
