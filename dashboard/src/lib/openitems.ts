import type { OpenItem, TimelineEvent } from "../api";

export interface OpenGroup {
  key: string;
  kind: OpenItem["kind"];
  name: string;
  system: boolean;
  first: number;
  last: number;
  /** Open at all, in ms: two tabs of one site at the same time count once. */
  openMs: number;
  /** Really used (in front, not idle), in ms. null = not known: a program without a window, a local file, a browser page. */
  usedMs: number | null;
  soundSec: number;
  titles: OpenItem[];
}

/** Length of the union of intervals. */
export function unionMs(spans: [number, number][]): number {
  let total = 0;
  let end = -Infinity;
  for (const [a, b] of [...spans].sort((x, y) => x[0] - y[0])) {
    if (b <= end) continue;
    total += b - Math.max(a, end);
    end = b;
  }
  return total;
}

/** One line per site or program, the longest open first. `used` comes from the timeline, never from open items. */
export function groupItems(items: OpenItem[], events: TimelineEvent[]): OpenGroup[] {
  const groups = new Map<string, { g: OpenGroup; spans: [number, number][] }>();
  for (const i of items) {
    const name = (i.kind === "tab" ? i.domain : i.app_name) ?? "unknown";
    const key = `${i.kind}|${name.toLowerCase()}`;
    const [a, b] = [Date.parse(i.started_at), Date.parse(i.ended_at)];
    let e = groups.get(key);
    if (!e) {
      const g: OpenGroup = { key, kind: i.kind, name, system: i.system, first: a, last: b, openMs: 0, usedMs: 0, soundSec: 0, titles: [] };
      groups.set(key, (e = { g, spans: [] }));
    }
    e.spans.push([a, b]);
    e.g.first = Math.min(e.g.first, a);
    e.g.last = Math.max(e.g.last, b);
    e.g.system = e.g.system && i.system;
    e.g.soundSec += i.sound_sec;
    e.g.titles.push(i);
  }
  const used = new Map<string, number>();
  for (const ev of events) {
    if (ev.is_idle) continue;
    const name = ev.source === "web" ? ev.domain : ev.app_name;
    if (!name) continue;
    const key = `${ev.source === "web" ? "tab" : "app"}|${name.toLowerCase()}`;
    used.set(key, (used.get(key) ?? 0) + Date.parse(ev.ended_at) - Date.parse(ev.started_at));
  }
  return [...groups.values()]
    .map(({ g, spans }) => ({
      ...g,
      openMs: unionMs(spans),
      usedMs: g.kind === "program" || g.name.startsWith("(") ? null : used.get(g.kind === "tab" ? g.key : `app|${g.name.toLowerCase()}`) ?? 0,
    }))
    .sort((x, y) => y.openMs - x.openMs || x.name.localeCompare(y.name));
}
