/**
 * Pure logic (no chrome.* calls): turns "which tabs are open right now" into items with a start and an end.
 * A tab still open is handed out again and again with the same start and a later end; the server moves its end forward.
 * A page that is no website (a local file, the browser's own pages) has only its title, never its address.
 * Only the site, the page title, whether it plays sound and (with tracking.record_links) the link without anything
 * after ? or #. Never page content.
 */
import { domainOf, linkOf } from "./tracker.js";

export interface OpenTab {
  id?: number;
  url?: string;
  title?: string;
  audible?: boolean;
  incognito?: boolean;
}

export interface OpenItem {
  item: string;
  app: string;
  domain: string;
  title: string;
  url?: string;
  sound_sec: number;
  started_at: string;
  ended_at: string;
}

interface Span {
  tab: string;
  domain: string;
  title: string;
  url: string | null;
  start: number;
  end: number;
  soundMs: number;
  audible: boolean;
}

const MAX_TITLE = 500;
/** A title that changes all the time on the same page (a timer) must not become thousands of items. */
const MAX_TITLES_PER_HOUR = 30;
const HOUR_MS = 3_600_000;
const MAX_CLOSED = 2000;
/** The browser wakes us at least every 30 s: longer means the laptop slept. */
const MAX_PAUSE_MS = 90_000;
/** Per native message (the host reads at most 1 MB). */
export const MAX_PER_MESSAGE = 200;

/** Never half an emoji at the cut. */
function cut(s: string): string {
  return [...s.slice(0, MAX_TITLE * 2)].slice(0, MAX_TITLE).join("");
}

/** The site; for pages that are no websites a fixed name, so that they are seen too (and the extension is known to work). */
function siteOf(url: string | undefined): string | null {
  const domain = domainOf(url);
  if (domain !== null || !url) return domain;
  if (/^file:/i.test(url)) return "(local file)";
  return /^(chrome|edge|about|chrome-extension|extension|devtools|view-source|data|blob):/i.test(url) ? "(browser page)" : null;
}

export class OpenTabs {
  private open = new Map<string, Span>();
  private titles = new Map<string, number>();
  private titlesSince = 0;
  private closed: Span[] = [];
  private unsent: OpenItem[] = [];
  private last = 0;
  private on = false;
  private links = false;

  constructor(private readonly app: string) {}

  get recording(): boolean {
    return this.on;
  }

  get openCount(): number {
    return this.open.size;
  }

  /** tracking and open_items_enabled, from the agent. */
  setOn(on: boolean): void {
    if (!on) this.closeAll();
    this.on = on;
  }

  /** tracking.record_links; switching it off also drops links not sent yet. */
  setLinks(on: boolean): void {
    this.links = on;
    if (on) return;
    for (const s of [...this.open.values(), ...this.closed]) s.url = null;
    for (const i of this.unsent) delete i.url;
  }

  update(tabs: OpenTab[], now: number): void {
    if (!this.on) return;
    if (now < this.last || now - this.last > MAX_PAUSE_MS) this.closeAll();
    this.last = now;
    if (now < this.titlesSince || now - this.titlesSince >= HOUR_MS) {
      this.titles.clear();
      this.titlesSince = now;
    }
    const seen = new Set<string>();
    for (const t of tabs) {
      const domain = siteOf(t.url);
      if (domain === null || t.id === undefined || t.incognito) continue;
      const tab = String(t.id);
      const title = cut(t.title ?? "");
      const url = this.links ? linkOf(t.url) : null;
      const key = JSON.stringify([tab, domain, title, url]);
      let span = this.open.get(key);
      if (!span) {
        const page = `${tab} ${t.url}`; // only compared here, never recorded
        const n = this.titles.get(page) ?? 0;
        const before = [...this.open].find(([, s]) => s.tab === tab && s.domain === domain);
        if (n >= MAX_TITLES_PER_HOUR && before) {
          // Too many titles of this page this hour: the one open now stays.
          span = before[1];
          seen.add(before[0]);
        } else {
          this.titles.set(page, n + 1);
          span = { tab, domain, title, url, start: now, end: now, soundMs: 0, audible: false };
          this.open.set(key, span);
          seen.add(key);
        }
      } else seen.add(key);
      if (span.audible) span.soundMs += now - span.end;
      span.end = now;
      span.audible = t.audible === true;
    }
    for (const [key, s] of [...this.open]) {
      if (seen.has(key)) continue;
      if (s.audible) s.soundMs += now - s.end;
      s.end = now; // it closed somewhere between the two looks
      this.close(key, s);
    }
  }

  /** Everything that closed since the last call, and everything still open. */
  take(): OpenItem[] {
    const out = [...this.closed, ...this.open.values()].filter((s) => s.end > s.start).map((s) => this.item(s));
    this.closed = [];
    this.unsent.push(...out);
    const all = this.unsent.slice(-MAX_CLOSED);
    this.unsent = [];
    return all;
  }

  /** Could not be sent: handed out again (the server ignores what it has already). */
  giveBack(items: OpenItem[]): void {
    this.unsent = [...items, ...this.unsent].slice(-MAX_CLOSED);
    if (!this.links) for (const i of this.unsent) delete i.url;
  }

  private item(s: Span): OpenItem {
    return {
      item: s.tab,
      app: this.app,
      domain: s.domain,
      title: s.title,
      ...(s.url ? { url: s.url } : {}),
      sound_sec: Math.round(s.soundMs / 1000),
      started_at: new Date(s.start).toISOString(),
      ended_at: new Date(s.end).toISOString(),
    };
  }

  private closeAll(): void {
    for (const [key, s] of [...this.open]) this.close(key, s);
  }

  private close(key: string, s: Span): void {
    this.open.delete(key);
    this.closed.push(s);
    if (this.closed.length > MAX_CLOSED) this.closed.shift();
  }
}
