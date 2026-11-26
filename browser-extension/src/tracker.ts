/**
 * Pure tracking logic (no chrome.* calls) so it can be unit-tested.
 * Turns "which tab is active right now" into {domain, title, started_at, ended_at} spans.
 * Only the domain and the page title are recorded: never the full URL, page content or keystrokes.
 */

export interface WebEvent {
  domain: string;
  title: string;
  started_at: string;
  ended_at: string;
}

/** The active tab of the focused browser window, or null when the browser is not focused / user idle. */
export interface ActiveTab {
  url?: string;
  title?: string;
}

const MAX_TITLE = 2000;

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

export class Tracker {
  private current: { domain: string; title: string; start: number } | null = null;
  private buffer: WebEvent[] = [];
  private tracking = false;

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

  /** Server state from the agent: record only while tracking (WORKING). */
  setTracking(on: boolean, now: number, tab: ActiveTab | null): void {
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
    const domain = tab ? domainOf(tab.url) : null;
    const title = (tab?.title ?? "").slice(0, MAX_TITLE);
    if (this.current && domain === this.current.domain && title === this.current.title) return;
    this.close(now);
    if (this.tracking && domain) this.current = { domain, title, start: now };
  }

  /** Periodic flush: close the open span at `now` and continue it as a new span. */
  cut(now: number): void {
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

  private close(now: number): void {
    const c = this.current;
    this.current = null;
    if (!c || now - c.start < this.minSpanMs) return;
    this.buffer.push({
      domain: c.domain,
      title: c.title,
      started_at: new Date(c.start).toISOString(),
      ended_at: new Date(now).toISOString(),
    });
    this.trim();
  }

  private trim(): void {
    if (this.buffer.length > this.maxBuffered) this.buffer.splice(0, this.buffer.length - this.maxBuffered);
  }
}
