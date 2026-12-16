import { useSyncExternalStore } from "react";
import type { Role } from "./api";

export interface Session {
  token: string;
  role: Role;
  name: string;
  /** epoch ms */
  expiresAt: number;
}

const KEY = "monitor.session";
const listeners = new Set<() => void>();
let cached: Session | null | undefined;
let expiryTimer: ReturnType<typeof setTimeout> | undefined;

/** Sign out when the token expires, even if nothing calls get() (setTimeout tops out at ~24 days: check again then). */
function scheduleExpiry(s: Session | null) {
  clearTimeout(expiryTimer);
  expiryTimer = undefined;
  if (!s) return;
  expiryTimer = setTimeout(
    () => {
      if (cached && cached.expiresAt <= Date.now()) session.clear();
      else scheduleExpiry(cached ?? null);
    },
    Math.min(Math.max(s.expiresAt - Date.now(), 0), 2_000_000_000),
  );
}

function read(): Session | null {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return null;
    const s = JSON.parse(raw) as Session;
    return s.expiresAt > Date.now() ? s : null;
  } catch {
    return null;
  }
}

/** Expiry from the JWT itself (falls back to 12 h). */
function jwtExpiry(token: string): number {
  try {
    const payload = JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    if (typeof payload.exp === "number") return payload.exp * 1000;
  } catch {
    /* ignore */
  }
  return Date.now() + 12 * 3600_000;
}

function roleFromJwt(token: string): Role | null {
  try {
    return JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).role ?? null;
  } catch {
    return null;
  }
}

export const session = {
  get(): Session | null {
    if (cached === undefined) {
      cached = read();
      scheduleExpiry(cached);
    }
    if (cached && cached.expiresAt <= Date.now()) {
      // expired while the page is open: sign out properly so the app shows the login page, not a blank screen
      cached = null;
      queueMicrotask(() => session.clear());
    }
    return cached;
  },
  set(token: string, role: Role, name: string) {
    cached = { token, role, name, expiresAt: jwtExpiry(token) };
    try {
      localStorage.setItem(KEY, JSON.stringify(cached));
    } catch {
      /* private mode: keep in memory */
    }
    scheduleExpiry(cached);
    listeners.forEach((l) => l());
  },
  /** CRM single sign-on: token only; role is in the JWT, name is fetched later. */
  setFromSso(token: string) {
    session.set(token, roleFromJwt(token) ?? "manager", "");
  },
  clear() {
    cached = null;
    scheduleExpiry(null);
    try {
      localStorage.removeItem(KEY);
    } catch {
      /* ignore */
    }
    listeners.forEach((l) => l());
  },
  subscribe(l: () => void) {
    listeners.add(l);
    return () => listeners.delete(l);
  },
};

export function useSession(): Session | null {
  return useSyncExternalStore(session.subscribe, session.get, () => null);
}

/** What each role may open (mirrors backend require_roles). */
export const can = {
  screenshots: (r: Role) => r === "owner" || r === "hr" || r === "it",
  openItems: (r: Role) => r === "owner" || r === "hr" || r === "it",
  devices: (r: Role) => r === "owner" || r === "hr" || r === "it",
  resolveAlerts: (r: Role) => r === "owner" || r === "hr" || r === "it",
  config: (r: Role) => r === "owner" || r === "it",
  audit: (r: Role) => r === "owner" || r === "hr",
};
