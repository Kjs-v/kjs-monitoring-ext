/** 0 → "0m", 75 → "1h 15m" */
export function minutes(m: number | null | undefined): string {
  if (m === null || m === undefined || Number.isNaN(m)) return "–";
  const total = Math.round(m);
  const h = Math.floor(total / 60);
  const mm = total % 60;
  return h > 0 ? `${h}h ${mm}m` : `${mm}m`;
}

export function pct(p: number | null | undefined): string {
  return p === null || p === undefined ? "–" : `${Math.round(p)}%`;
}

export function time(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleString(undefined, { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** "5 min ago", "2 h ago", "3 d ago" */
export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, (now - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

/** Local calendar date as YYYY-MM-DD. */
export function isoDate(d: Date = new Date()): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function addDays(iso: string, days: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  return isoDate(new Date(y, m - 1, d + days));
}

/** "client_visit" → "Client visit" */
export function label(code: string): string {
  const s = code.replace(/[_.]/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export const STATE_LABEL: Record<string, string> = {
  WORKING: "Working",
  BREAK: "Break",
  OFF_DUTY: "Off duty",
  LOCKED: "Locked",
  OFFLINE: "Offline",
  NO_DEVICE: "No laptop",
};

export const ALERT_LABEL: Record<string, string> = {
  "lock.requested": "Unlock requested",
  "lock.rejected": "Unlock rejected",
  "lock.escalated": "Unlock escalated to backup approver",
  "agent.offline": "Laptop offline",
  "agent.tampered": "Agent tampering suspected",
  "crm.sync_failed": "CRM sync failing",
  "extension.silent": "Browser extension not reporting",
  "browser.other": "Another browser is open",
};
