/**
 * Pure tracking logic (no chrome.* calls) so it can be unit-tested.
 * Turns "which tab is active right now" into {domain, title, started_at, ended_at} spans.
 * Only the domain and the page title are recorded, plus the page link when tracking.record_links is on (without
 * anything after ? or #, which can hold passwords and search words). Never page content or keystrokes.
 */

export interface WebEvent {
  domain: string;
  title: string;
  url?: string;
  started_at: string;
  ended_at: string;
}

/** The active tab of the focused browser window, or null when the browser is not focused / user idle. */
export interface ActiveTab {
  url?: string;
  title?: string;
}

const MAX_TITLE = 2000;
const MAX_LINK = 1000;
/** No alarm tick or event for longer than this: the computer slept or the worker was stopped. */
export const MAX_GAP_MS = 90_000;

/** http(s) host without a leading "www.", lower case. Internal pages (chrome://, edge://, file:, extensions) → null. */
export function domainOf(url: string | undefined): string | null {
  if (!url) return null;
  let u: URL;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") return null;
  const host = u.hostname.toLowerCase().replace(/\.$/, "");
  if (!host) return null;
  return host.startsWith("www.") ? host.slice(4) : host;
}

/** The page link without login, query and fragment; null for anything that is not a website. */
export function linkOf(url: string | undefined): string | null {
  if (!url || domainOf(url) === null) return null;
  const u = new URL(url);
  return (u.origin + u.pathname).slice(0, MAX_LINK);
}

export class Tracker {
  private current: { domain: string; title: string; url: string | null; start: number } | null = null;
  private links = false;
  private buffer: WebEvent[] = [];
  private tracking = false;
  private lastSeen: number | null = null;

  constructor(
    private readonly minSpanMs = 1000,
    private readonly maxBuffered = 5000,
  ) {}

  get isTracking(): boolean {
    return this.tracking;
  }

  get pending(): number {
    return this.buffer.length;
  }

  get recordsLinks(): boolean {
    return this.links;
  }

  /** A span is open (the next cut() continues it). */
  get isOpen(): boolean {
    return this.current !== null;
  }

  /** Copy of the finished spans not taken yet (to keep them across a service-worker restart). */
  peek(): WebEvent[] {
    return [...this.buffer];
  }

  /**
   * The worker was alive at `now` (alarm tick or browser event). cut/switchTo/setTracking call it too,
   * after checking the gap since the previous one.
   */
  touch(now: number): void {
    this.lastSeen = now;
  }

  /** tracking.record_links, from the agent. Switching it off also drops links not sent yet. */
  setLinks(on: boolean): void {
    this.links = on;
    if (on) return;
    if (this.current) this.current.url = null;
    for (const e of this.buffer) delete e.url;
  }

  /** Server state from the agent: record only while tracking (WORKING). */
  setTracking(on: boolean, now: number, tab: ActiveTab | null): void {
    this.checkGap(now);
    if (!on) {
      this.close(now);
      this.tracking = false;
      return;
    }
    this.tracking = true;
    this.switchTo(tab, now);
  }

  /** Called whenever the active tab, its URL/title, window focus or idle state may have changed. */
  switchTo(tab: ActiveTab | null, now: number): void {
    this.checkGap(now);
    const domain = tab ? domainOf(tab.url) : null;
    const title = (tab?.title ?? "").slice(0, MAX_TITLE);
    const url = this.links && tab ? linkOf(tab.url) : null;
    const c = this.current;
    if (c && domain === c.domain && title === c.title && url === c.url) return;
    this.close(now);
    if (this.tracking && domain) this.current = { domain, title, url, start: now };
  }

  /** Periodic flush: close the open span at `now` and continue it as a new span. */
  cut(now: number): void {
    this.checkGap(now);
    const c = this.current;
    if (!c || now - c.start < this.minSpanMs) return;
    this.close(now);
    this.current = { ...c, start: now };
  }

  /** Remove and return finished spans. */
  take(): WebEvent[] {
    const out = this.buffer;
    this.buffer = [];
    return out;
  }

  /** Put spans back after a failed send (oldest dropped beyond the limit). */
  restore(events: WebEvent[]): void {
    this.buffer = [...events, ...this.buffer];
    this.trim();
  }

  /** After a long silence (sleep), the open span ends when the worker was last alive, not now. */
  private checkGap(now: number): void {
    if (this.lastSeen !== null && now - this.lastSeen > MAX_GAP_MS) this.close(this.lastSeen);
    this.touch(now);
  }

  private close(now: number): void {
    const c = this.current;
    this.current = null;
    if (!c || now - c.start < this.minSpanMs) return;
    this.buffer.push({
      domain: c.domain,
      title: c.title,
      ...(c.url ? { url: c.url } : {}),
      started_at: new Date(c.start).toISOString(),
      ended_at: new Date(now).toISOString(),
    });
    this.trim();
  }

  private trim(): void {
    if (this.buffer.length > this.maxBuffered) this.buffer.splice(0, this.buffer.length - this.maxBuffered);
  }
}
